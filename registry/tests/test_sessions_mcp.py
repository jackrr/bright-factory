import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import idle
from fastapi.testclient import TestClient
from test_loops import FakeSource

from bright_registry.harness import message_text
from bright_registry.loops import Loop
from bright_registry.main import create_app
from bright_registry.registry import ME
from bright_registry.skills import Skill


def rpc(client, token, method, params=None):
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
    )


def call(client, token, tool, **arguments):
    r = rpc(client, token, "tools/call", {"name": tool, "arguments": arguments})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def ok(client, token, tool, **arguments):
    result = call(client, token, tool, **arguments)
    assert not result.get("isError"), result
    return result["structuredContent"]


def error(client, token, tool, **arguments) -> str:
    result = call(client, token, tool, **arguments)
    assert result["isError"], result
    return result["content"][0]["text"]


def statuses(registry, *ids):
    return [registry.session(i).status.root for i in ids]


def agent_session(client, registry):
    s = registry.create_session(ME, harness="fake")
    return s, client.portal.call(registry.issue_token, s.id)


def test_needs_a_session_token(client, registry):
    _, token = agent_session(client, registry)
    assert rpc(client, "nope", "tools/list").status_code == 401
    assert rpc(client, "", "tools/list").status_code == 401
    tools = rpc(client, token, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "spawn_session",
        "send_to_session",
        "send_to_parent",
        "list_children",
        "ask_parent",
        "answer_child",
        "close_session",
        "share_link",
        "list_loops",
        "save_loop",
        "delete_loop",
        "load_skill",
    }


def test_spawn_and_message_children(client, registry, harness):
    parent, token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="find a recipe")
    other = ok(client, token, "spawn_session", task="pick music", harness="other", app="music")
    idle(client, registry)

    assert child["parent_id"] == parent.id and child["origin"] == "agent"
    assert child["harness"] == "fake"
    assert (other["harness"], other["sandbox"]) == ("other", "music")
    assert harness.prompts(child["id"]) == [["find a recipe"]]

    sent = ok(client, token, "send_to_session", child_id=child["id"], message="vegetarian")
    assert sent["queued"] is False
    idle(client, registry)
    assert harness.prompts(child["id"])[-1] == ["vegetarian"]

    children = ok(client, token, "list_children")["result"]
    assert [(c["id"], c["status"]) for c in children] == [
        (child["id"], "idle"),
        (other["id"], "idle"),
    ]


def test_a_token_reaches_only_its_own_children(client, registry):
    _, token = agent_session(client, registry)
    stranger, stranger_token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="t")
    child_token = client.portal.call(registry.issue_token, child["id"])

    assert "Forbidden" in error(
        client, stranger_token, "send_to_session", child_id=child["id"], message="hi"
    )
    assert "Forbidden" in error(
        client, child_token, "send_to_session", child_id=stranger.id, message="hi"
    )
    assert ok(client, stranger_token, "list_children")["result"] == []
    assert "unknown harness" in error(client, token, "spawn_session", task="t", harness="x")


def test_closed_sessions_lose_their_token_and_reach(client, registry, harness):
    parent, token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="t")
    child_token = client.portal.call(registry.issue_token, child["id"])
    idle(client, registry)
    client.portal.call(registry.close, parent.id, child["id"])

    assert rpc(client, child_token, "tools/list").status_code == 401
    assert "closed" in error(client, token, "send_to_session", child_id=child["id"], message="hi")
    idle(client, registry)
    assert statuses(registry, child["id"]) == ["done"]
    assert harness.prompts(child["id"]) == [["t"]]


def test_close_session_closes_the_caller_and_archives_loop_sessions(client, registry):
    run = registry.create_session(ME, harness="fake", origin="loop")
    token = client.portal.call(registry.issue_token, run.id)
    mine = registry.create_session(ME, harness="fake")
    mine_token = client.portal.call(registry.issue_token, mine.id)

    assert "cannot close a session as 'sleeping'" in error(
        client, token, "close_session", status="sleeping"
    )
    ok(client, token, "close_session")
    idle(client, registry)

    assert statuses(registry, run.id) == ["done"]
    assert registry.store.archived(run.id) is True
    assert rpc(client, token, "tools/list").status_code == 401

    ok(client, mine_token, "close_session", status="failed")
    idle(client, registry)
    assert statuses(registry, mine.id) == ["failed"]
    assert registry.store.archived(mine.id) is False


def test_ask_parent_and_answer_child(client, registry, harness):
    parent, token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="t")
    idle(client, registry)
    child_token = client.portal.call(registry.issue_token, child["id"])

    asked = [
        ok(client, child_token, "ask_parent", question=q) for q in ("oven or stove?", "salt?")
    ]
    assert "end your turn" in asked[0]["instructions"]
    idle(client, registry)
    assert statuses(registry, child["id"]) == ["waiting-on-parent"]
    assert [c["status"] for c in ok(client, token, "list_children")["result"]] == [
        "waiting-on-parent"
    ]
    assert [p for turn in harness.prompts(parent.id) for p in turn] == [
        f"Question {a['question_id']} from child session {child['id']}: {q}"
        for a, q in zip(asked, ("oven or stove?", "salt?"))
    ]

    ok(client, token, "answer_child", question_id=asked[1]["question_id"], answer="a pinch")
    ok(client, token, "answer_child", question_id=asked[0]["question_id"], answer="oven")
    idle(client, registry)
    answers = [p for turn in harness.prompts(child["id"])[1:] for p in turn]
    assert answers == [
        f"Answer to your question {asked[1]['question_id']}: a pinch",
        f"Answer to your question {asked[0]['question_id']}: oven",
    ]
    assert "already answered" in error(
        client, token, "answer_child", question_id=asked[0]["question_id"], answer="x"
    )


def test_send_to_parent_wakes_it_with_the_message(client, registry, harness):
    parent, token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="t")
    idle(client, registry)
    child_token = client.portal.call(registry.issue_token, child["id"])

    ok(client, child_token, "send_to_parent", message="opened #42")
    idle(client, registry)
    assert harness.prompts(parent.id) == [
        [f"Message from child session {child['id']}: opened #42"]
    ]
    assert "no parent" in error(client, token, "send_to_parent", message="hi")


def test_only_the_asked_parent_answers(client, registry):
    _, token = agent_session(client, registry)
    _, stranger_token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="t")
    child_token = client.portal.call(registry.issue_token, child["id"])
    q = ok(client, child_token, "ask_parent", question="?")["question_id"]

    assert "Forbidden" in error(client, stranger_token, "answer_child", question_id=q, answer="x")
    assert "Forbidden" in error(client, child_token, "answer_child", question_id=q, answer="x")


def test_a_top_level_question_goes_to_me(client, registry):
    s, token = agent_session(client, registry)
    q = ok(client, token, "ask_parent", question="which flight?")["question_id"]

    assert statuses(registry, s.id) == ["needs-me"]
    last = registry.transcript(s.id)[-1].message
    assert message_text(last) == f"Question {q} from child session {s.id}: which flight?"
    client.portal.call(registry.answer, ME, q, "the early one")
    idle(client, registry)
    assert statuses(registry, s.id) == ["idle"]


def test_share_link_posts_a_link_in_the_callers_conversation(client, registry):
    s, token = agent_session(client, registry)
    m = ok(
        client,
        token,
        "share_link",
        url="https://jf.test/p/1",
        title="Rainy day",
        kind="jellyfin-playlist",
    )

    link = registry.transcript(s.id)[-1].message
    assert link.id == m["id"] and link.role.root == "agent" and link.sender_id == s.id
    assert link.parts[0].root.model_dump(mode="json") == {
        "type": "link",
        "url": "https://jf.test/p/1",
        "title": "Rainy day",
        "kind": "jellyfin-playlist",
    }


def test_load_skill_gives_the_body_of_one_of_the_callers_harness_skills(client, registry):
    registry.skills = {"fake": {"inbox": Skill("inbox", "The inbox.", "File it in Linear.")}}
    _, token = agent_session(client, registry)
    other = registry.create_session(ME, harness="other")
    other_token = client.portal.call(registry.issue_token, other.id)

    assert call(client, token, "load_skill", name="inbox")["content"][0]["text"] == (
        "File it in Linear."
    )
    assert "no skill 'nope'; yours are: inbox" in error(client, token, "load_skill", name="nope")
    assert "yours are: none" in error(client, other_token, "load_skill", name="inbox")


LOOP = {
    "name": "review",
    "source": "fake",
    "triggers": [{"event": "opened"}],
    "prompt": "Review it.",
}


@pytest.fixture
def loop_client(registry):
    with TestClient(create_app(registry, sources={"fake": FakeSource()})) as c:
        yield c


def pending_approval(client, registry, session_id):
    # On the registry's loop, so as not to race request_approval or share its sqlite connection.
    def pending():
        if not registry._approvals:
            return None
        approval_id, a = next(iter(registry._approvals.items()))
        return approval_id, a, statuses(registry, session_id)

    deadline = time.monotonic() + 5
    while (found := client.portal.call(pending)) is None:
        assert time.monotonic() < deadline, "no approval became pending"
        time.sleep(0.01)
    approval_id, a, status = found
    assert a.session_id == session_id
    assert status == ["needs-me"]
    return approval_id, a.part.action


@pytest.mark.parametrize("decision", ["approved", "denied"])
def test_saving_a_loop_waits_for_my_approval(loop_client, registry, decision):
    client = loop_client
    s, token = agent_session(client, registry)
    loops = client.app.state.loops
    with ThreadPoolExecutor() as pool:
        saving = pool.submit(call, client, token, "save_loop", loop=LOOP)
        approval_id, action = pending_approval(client, registry, s.id)
        assert action.startswith("Create loop review:\n")
        assert loops.get("review") is None
        client.portal.call(registry.decide, s.id, approval_id, decision)
        result = saving.result()

    if decision == "approved":
        assert not result.get("isError")
        assert loops.get("review").prompt == "Review it."
        assert [lp["name"] for lp in ok(client, token, "list_loops")["result"]] == ["review"]
    else:
        assert "denied by me" in result["content"][0]["text"]
        assert loops.get("review") is None


def test_replacing_or_deleting_a_loop_shows_what_it_was(loop_client, registry):
    client = loop_client
    s, token = agent_session(client, registry)
    loops = client.app.state.loops
    client.portal.call(loops.save, Loop.model_validate(LOOP))
    with ThreadPoolExecutor() as pool:
        saving = pool.submit(call, client, token, "save_loop", loop={**LOOP, "prompt": "Again."})
        approval_id, action = pending_approval(client, registry, s.id)
        assert action.startswith("Replace loop review:\n") and "was:" in action
        client.portal.call(registry.decide, s.id, approval_id, "approved")
        saving.result()

        deleting = pool.submit(call, client, token, "delete_loop", name="review")
        approval_id, action = pending_approval(client, registry, s.id)
        assert action == "Delete loop review"
        client.portal.call(registry.decide, s.id, approval_id, "approved")
        deleting.result()
    assert loops.get("review") is None


def test_a_bad_loop_is_refused_before_asking_me(loop_client, registry):
    _, token = agent_session(loop_client, registry)
    assert "unknown source" in error(
        loop_client, token, "save_loop", loop={**LOOP, "source": "nope"}
    )
    assert not registry._approvals


def test_seeded_loops_are_refused_without_asking_me(loop_client, registry):
    client = loop_client
    _, token = agent_session(client, registry)
    client.portal.call(client.app.state.loops.seed, [Loop.model_validate(LOOP)])

    assert "registry config" in error(client, token, "save_loop", loop={**LOOP, "prompt": "x"})
    assert "registry config" in error(client, token, "delete_loop", name="review")
    assert not registry._approvals
    (listed,) = ok(client, token, "list_loops")["result"]
    assert listed["seeded"] is True
