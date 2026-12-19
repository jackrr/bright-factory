from conftest import idle

from bright_registry.harness import message_text
from bright_registry.registry import ME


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
        "list_children",
        "ask_parent",
        "answer_child",
        "share_link",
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
