import asyncio

import pytest
from bright_protocol import Message, TextPart
from fastapi.testclient import TestClient

from bright_registry.harness import Turn, TurnCutOff, message_text
from bright_registry.main import create_app
from bright_registry.registry import ME, Forbidden, Registry, RegistryError
from bright_registry.store import Store, now

pytestmark = pytest.mark.anyio


class FakeHarness:
    def __init__(self):
        self.turns: list[Turn] = []
        self.behavior = {}
        self.closed: list[str] = []
        self.cancelled: list[str] = []

    async def run_turn(self, turn: Turn) -> None:
        self.turns.append(turn)
        if fn := self.behavior.get(turn.session.id):
            await fn(turn)
        else:
            turn.emit([text("ok")])

    async def cancel(self, session_id: str) -> None:
        self.cancelled.append(session_id)

    async def close(self, session_id: str) -> None:
        self.closed.append(session_id)

    async def aclose(self) -> None:
        pass

    def prompts(self, session_id: str) -> list[list[str]]:
        return [
            [message_text(m) for m in t.prompt]
            for t in self.turns
            if t.session.id == session_id
        ]


def text(s: str) -> TextPart:
    return TextPart(type="text", text=s)


def status(registry, session_id):
    return registry.session(session_id).status.root


def statuses(registry, *ids):
    return [status(registry, i) for i in ids]


async def test_session_tree_parent_comes_from_caller(registry):
    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")
    grandchild = registry.create_session(child.id, harness="fake")

    assert top.parent_id is None and top.origin.root == "me"
    assert child.parent_id == top.id and child.origin.root == "agent"
    assert [s.id for s in registry.tree(top.id)] == [top.id, child.id, grandchild.id]
    assert [s.id for s in registry.children(top.id)] == [child.id]
    with pytest.raises(Forbidden):
        registry.create_session(child.id, harness="fake", parent_id=top.id)


async def test_external_sessions_name_a_parent_or_default_to_me(registry):
    top = registry.create_session(ME, harness="fake")
    looped = registry.create_session(ME, harness="fake", origin="loop", parent_id=top.id)
    script = registry.create_session(ME, harness="fake", origin="script")

    assert looped.parent_id == top.id
    assert script.parent_id is None


async def test_inbound_message_starts_a_turn(registry, harness):
    s = registry.create_session(ME, harness="fake", task=[text("hello")])
    await registry.idle()

    assert harness.prompts(s.id) == [["hello"]]
    assert [message_text(e.message) for e in registry.transcript(s.id)] == ["hello", "ok"]
    assert status(registry, s.id) == "idle"


async def test_messages_wait_for_the_turn_boundary(registry, harness):
    gate = asyncio.Event()

    async def slow(turn):
        await gate.wait()
        turn.emit([text("done")])

    s = registry.create_session(ME, harness="fake")
    harness.behavior[s.id] = slow
    registry.send(ME, s.id, [text("first")])
    await asyncio.sleep(0)
    registry.send(ME, s.id, [text("second")])
    registry.send(ME, s.id, [text("third")])
    assert status(registry, s.id) == "working"
    gate.set()
    await registry.idle()

    assert harness.prompts(s.id) == [["first"], ["second", "third"]]
    assert [message_text(e.message) for e in registry.transcript(s.id)] == [
        "first",
        "done",
        "second",
        "third",
        "done",
    ]


async def test_ask_parent_and_answer(registry, harness):
    parent = registry.create_session(ME, harness="fake")
    child = registry.create_session(parent.id, harness="fake")
    asked = {}

    async def ask(turn):
        if "id" not in asked:
            asked["id"] = registry.ask_parent(child.id, "which colour?")

    async def answer(turn):
        q = next(p.root for m in turn.prompt for p in m.parts if p.root.type == "question")
        registry.answer(parent.id, q.question_id, "blue")

    harness.behavior[child.id] = ask
    harness.behavior[parent.id] = answer
    registry.send(parent.id, child.id, [text("paint it")])
    await registry.idle()

    qid = asked["id"]
    assert harness.prompts(parent.id) == [
        [f"Question {qid} from child session {child.id}: which colour?"]
    ]
    assert harness.prompts(child.id) == [
        ["paint it"],
        [f"Answer to your question {qid}: blue"],
    ]
    assert registry.transcript(child.id)[-1].message.parts[0].root.type == "answer"


async def test_child_waits_on_parent_until_answered(registry, harness):
    parent = registry.create_session(ME, harness="fake")
    child = registry.create_session(parent.id, harness="fake")
    gate = asyncio.Event()

    async def busy(turn):
        await gate.wait()

    harness.behavior[parent.id] = busy
    registry.send(ME, parent.id, [text("work")])
    await asyncio.sleep(0)
    qid = registry.ask_parent(child.id, "?")

    assert status(registry, child.id) == "waiting-on-parent"
    assert harness.prompts(parent.id) == [["work"]]
    gate.set()
    await registry.idle()
    assert len(harness.prompts(parent.id)) == 2
    assert status(registry, child.id) == "waiting-on-parent"

    registry.answer(parent.id, qid, "!")
    await registry.idle()
    assert status(registry, child.id) == "idle"


async def test_top_level_question_needs_me(registry, harness):
    top = registry.create_session(ME, harness="fake")
    qid = registry.ask_parent(top.id, "ok to buy?")

    assert status(registry, top.id) == "needs-me"
    assert registry.transcript(top.id)[-1].message.parts[0].root.type == "question"
    assert harness.turns == []

    registry.answer(ME, qid, "yes")
    await registry.idle()
    assert harness.prompts(top.id) == [[f"Answer to your question {qid}: yes"]]


async def test_child_waits_while_any_question_is_open(registry, harness):
    parent = registry.create_session(ME, harness="fake")
    child = registry.create_session(parent.id, harness="fake")
    first = registry.ask_parent(child.id, "one?")
    second = registry.ask_parent(child.id, "two?")
    await registry.idle()

    registry.answer(parent.id, first, "1")
    await registry.idle()
    assert status(registry, child.id) == "waiting-on-parent"

    registry.answer(parent.id, second, "2")
    await registry.idle()
    assert status(registry, child.id) == "idle"


async def test_mail_after_asking_keeps_child_waiting(registry, harness):
    parent = registry.create_session(ME, harness="fake")
    child = registry.create_session(parent.id, harness="fake")

    async def ask_then_get_mail(turn):
        if len(harness.prompts(child.id)) == 1:
            registry.ask_parent(child.id, "?")
            registry.send(ME, child.id, [text("meanwhile")])

    harness.behavior[child.id] = ask_then_get_mail
    registry.send(parent.id, child.id, [text("go")])
    await registry.idle()

    assert harness.prompts(child.id) == [["go"], ["meanwhile"]]
    assert status(registry, child.id) == "waiting-on-parent"


async def test_decision_keeps_child_waiting_on_its_question(registry, harness):
    parent = registry.create_session(ME, harness="fake")
    child = registry.create_session(parent.id, harness="fake")
    gate = asyncio.Event()

    async def ask_then_approve(turn):
        registry.ask_parent(child.id, "?")
        await turn.request_approval("rm", None)
        await gate.wait()

    harness.behavior[child.id] = ask_then_approve
    registry.send(parent.id, child.id, [text("go")])
    while status(registry, child.id) != "needs-me":
        await asyncio.sleep(0)

    approval = registry.transcript(child.id)[-1].message.parts[0].root
    registry.decide(child.id, approval.approval_id, "approved")
    assert status(registry, child.id) == "waiting-on-parent"
    gate.set()
    await registry.idle()
    assert status(registry, child.id) == "waiting-on-parent"


async def test_question_goes_to_me_when_parent_is_closed(registry, harness):
    top = registry.create_session(ME, harness="fake")
    mid = registry.create_session(top.id, harness="fake")
    leaf = registry.create_session(mid.id, harness="fake")
    registry.close(top.id, mid.id)

    qid = registry.ask_parent(leaf.id, "help")
    await registry.idle()

    assert status(registry, leaf.id) == "needs-me"
    assert harness.prompts(top.id) == []
    assert harness.prompts(mid.id) == []
    with pytest.raises(Forbidden):
        registry.answer(top.id, qid, "!")


async def test_open_question_goes_to_me_when_parent_closes(registry, harness):
    top = registry.create_session(ME, harness="fake")
    mid = registry.create_session(top.id, harness="fake")
    leaf = registry.create_session(mid.id, harness="fake")

    async def ignore(turn):
        pass

    harness.behavior[mid.id] = ignore
    harness.behavior[top.id] = ignore
    qid = registry.ask_parent(leaf.id, "help")
    await registry.idle()
    registry.close(ME, mid.id, "failed")
    await registry.idle()

    assert harness.prompts(top.id) == [[f"Session {mid.id} is now failed."]]
    assert status(registry, leaf.id) == "needs-me"
    for caller in (mid.id, top.id):
        with pytest.raises(Forbidden):
            registry.answer(caller, qid, "late")
    registry.answer(ME, qid, "here")
    await registry.idle()


async def test_tokens_reach_only_parent_and_children(registry):
    top = registry.create_session(ME, harness="fake")
    a = registry.create_session(top.id, harness="fake")
    b = registry.create_session(top.id, harness="fake")
    a_child = registry.create_session(a.id, harness="fake")

    assert registry.authenticate(registry.issue_token(a.id)) == a.id
    with pytest.raises(Forbidden):
        registry.authenticate("nope")

    registry.send(a.id, top.id, [text("up")])
    registry.send(a.id, a_child.id, [text("down")])
    registry.send(ME, a_child.id, [text("me, anywhere")])
    for caller, target in [(a.id, b.id), (a_child.id, top.id), (b.id, a_child.id)]:
        with pytest.raises(Forbidden):
            registry.send(caller, target, [text("x")])
    await registry.idle()


async def test_send_to_child_takes_only_own_children(registry):
    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")

    registry.send_to_child(top.id, child.id, [text("down")])
    with pytest.raises(Forbidden):
        registry.send_to_child(child.id, top.id, [text("up")])
    await registry.idle()


async def test_closing_revokes_tokens_and_stops_the_session_acting(registry):
    top = registry.create_session(ME, harness="fake")
    token = registry.issue_token(top.id)
    registry.close(ME, top.id)

    with pytest.raises(Forbidden):
        registry.authenticate(token)
    with pytest.raises(Forbidden):
        registry.ask_parent(top.id, "?")
    with pytest.raises(Forbidden):
        registry.create_session(top.id, harness="fake")
    assert status(registry, top.id) == "done"
    await registry.idle()


async def test_only_me_reaches_a_closed_session(registry, harness):
    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")
    qid = registry.ask_parent(child.id, "?")
    await registry.idle()
    registry.close(top.id, child.id)

    with pytest.raises(RegistryError, match="closed"):
        registry.send(top.id, child.id, [text("more")])
    with pytest.raises(RegistryError, match="closed"):
        registry.answer(top.id, qid, "!")
    registry.close(ME, top.id)
    with pytest.raises(RegistryError, match="closed"):
        registry.send(child.id, top.id, [text("up")])
    await registry.idle()
    assert statuses(registry, top.id, child.id) == ["done", "done"]
    assert harness.prompts(child.id) == []


async def test_closing_a_loop_session_done_archives_it(registry, harness):
    run = registry.create_session(ME, harness="fake", origin="loop")
    failed = registry.create_session(ME, harness="fake", origin="loop")
    mine = registry.create_session(ME, harness="fake")

    registry.close(ME, run.id)
    registry.close(ME, failed.id, "failed")
    registry.close(ME, mine.id)
    await registry.idle()

    assert registry.store.archived(run.id) is True
    assert registry.store.archived(failed.id) is False
    assert registry.store.archived(mine.id) is False


async def test_a_loop_session_closing_itself_done_archives_it(registry, harness):
    run = registry.create_session(ME, harness="fake", origin="loop")

    registry.close(run.id, run.id)
    await registry.idle()

    assert status(registry, run.id) == "done"
    assert registry.store.archived(run.id) is True


async def test_closed_parent_is_not_reopened_by_a_child_closing(registry, harness):
    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")
    registry.close(ME, top.id)
    registry.close(ME, child.id, "failed")
    await registry.idle()

    assert status(registry, top.id) == "done"
    assert harness.prompts(top.id) == []


async def test_only_target_or_me_can_answer(registry):
    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")
    other = registry.create_session(ME, harness="fake")
    qid = registry.ask_parent(child.id, "?")

    with pytest.raises(Forbidden):
        registry.answer(other.id, qid, "!")
    registry.answer(ME, qid, "!")
    await registry.idle()


async def test_failed_turn_fails_session_and_tells_parent(registry, harness):
    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")

    async def boom(turn):
        raise RuntimeError("agent crashed")

    harness.behavior[child.id] = boom
    registry.send(top.id, child.id, [text("go")])
    await registry.idle()

    assert status(registry, child.id) == "failed"
    assert harness.prompts(top.id) == [[f"Session {child.id} is now failed."]]
    assert child.id in harness.closed


async def test_parent_closing_child_does_not_wake_parent(registry, harness):
    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")
    registry.close(top.id, child.id)
    await registry.idle()

    assert harness.turns == []
    assert harness.closed == [child.id]


async def test_message_to_closed_session_reopens_it(registry, harness):
    s = registry.create_session(ME, harness="fake")
    registry.close(ME, s.id)
    registry.send(ME, s.id, [text("one more thing")])
    await registry.idle()

    assert status(registry, s.id) == "idle"


async def test_bus_streams_transcript_and_status(registry):
    s = registry.create_session(ME, harness="fake")
    with registry.bus.subscribe() as events:
        registry.send(ME, s.id, [text("hi")])
        await registry.idle()
        seen = [await anext(events) for _ in range(4)]

    assert [
        message_text(e.message) if hasattr(e, "message") else e.session.status.root
        for e in seen
    ] == ["hi", "working", "ok", "idle"]


async def test_mail_from_an_unfinished_turn_survives_restart(tmp_path, harness):
    db = tmp_path / "registry.db"
    first = Registry(Store(db), {"fake": harness})
    s = first.create_session(ME, harness="fake")
    first.store.enqueue(
        Message(id="m1", session_id=s.id, role="user", created_at=now(), parts=[text("taken")])
    )
    first.store.take_mailbox(s.id)
    first.store.enqueue(
        Message(id="m2", session_id=s.id, role="user", created_at=now(), parts=[text("pending")])
    )

    second = Registry(Store(db), {"fake": harness})
    second.resume()
    await second.idle()

    assert harness.prompts(s.id) == [["taken", "pending"]]
    assert [message_text(e.message) for e in second.transcript(s.id)] == [
        "taken",
        "pending",
        "ok",
    ]
    assert second.store.sessions_with_mail() == []


async def test_resume_settles_a_session_left_working_without_mail(tmp_path, harness):
    """A kill after a turn's mail was acked, but before its status settled, leaves
    the session working with nothing to run: resume settles it, not re-runs it."""
    db = tmp_path / "registry.db"
    first = Registry(Store(db), {"fake": harness})
    s = first.create_session(ME, harness="fake")
    first.store.enqueue(
        Message(id="m1", session_id=s.id, role="user", created_at=now(), parts=[text("go")])
    )
    ids, _ = first.store.take_mailbox(s.id)
    first.store.ack_mailbox(ids)
    first.store.set_status(s.id, "working")

    second = Registry(Store(db), {"fake": harness})
    second.resume()
    await second.idle()

    assert status(second, s.id) == "idle"
    assert harness.prompts(s.id) == []


async def test_resume_reruns_the_turn_of_a_session_left_working(tmp_path, harness):
    """A session the kill took mid-turn, its mail still unacked, is kicked on
    restart: its turn runs again."""
    db = tmp_path / "registry.db"
    first = Registry(Store(db), {"fake": harness})
    s = first.create_session(ME, harness="fake")
    first.store.enqueue(
        Message(id="m1", session_id=s.id, role="user", created_at=now(), parts=[text("go")])
    )
    first.store.take_mailbox(s.id)
    first.store.set_status(s.id, "working")

    second = Registry(Store(db), {"fake": harness})
    second.resume()
    await second.idle()

    assert harness.prompts(s.id) == [["go"]]
    assert status(second, s.id) == "idle"
    assert second.store.sessions_with_mail() == []


async def test_a_cut_off_turn_keeps_its_mail_and_is_re_run(tmp_path, harness):
    """A turn the agent cut off without the user stopping it — e.g. a rebuild killed
    it mid-turn — leaves its mail unacked: the session isn't failed, and a resume or
    a sweep re-runs the turn instead of the mail being dropped."""
    db = tmp_path / "registry.db"
    first = Registry(Store(db), {"fake": harness})
    s = first.create_session(ME, harness="fake", task=[text("go")])

    async def cut_off(turn):
        raise TurnCutOff(turn.session.id)

    harness.behavior[s.id] = cut_off
    await first.idle()

    assert status(first, s.id) == "idle"
    assert first.store.sessions_with_mail() == [s.id]
    await first.shutdown()

    second = Registry(Store(db), {"fake": harness})
    second.resume()
    await second.idle()

    # The re-run is cut off again, and the mail is still kept.
    assert harness.prompts(s.id) == [["go"], ["go"]]
    assert second.store.sessions_with_mail() == [s.id]

    async def ok(turn):
        turn.emit([text("ok")])

    harness.behavior[s.id] = ok
    second.sweep()
    await second.idle()

    assert [message_text(e.message) for e in second.transcript(s.id)] == ["go", "ok"]
    assert second.store.sessions_with_mail() == []


async def test_sweep_settles_a_session_left_working(registry, harness):
    s = registry.create_session(ME, harness="fake")
    registry.store.set_status(s.id, "working")

    registry.sweep()

    assert status(registry, s.id) == "idle"
    assert harness.turns == []


async def test_sweep_wakes_a_session_with_mail_no_turn_is_taking(registry, harness):
    s = registry.create_session(ME, harness="fake")
    registry.store.enqueue(
        Message(id="m1", session_id=s.id, role="user", created_at=now(), parts=[text("go")])
    )

    registry.sweep()
    await registry.idle()

    assert harness.prompts(s.id) == [["go"]]
    assert status(registry, s.id) == "idle"
    assert registry.store.sessions_with_mail() == []


async def test_sweep_leaves_a_busy_session_alone(registry, harness):
    gate = asyncio.Event()

    async def slow(turn):
        await gate.wait()

    s = registry.create_session(ME, harness="fake")
    harness.behavior[s.id] = slow
    registry.send(ME, s.id, [text("go")])
    await asyncio.sleep(0)
    registry.sweep()
    gate.set()
    await registry.idle()

    assert harness.prompts(s.id) == [["go"]]
    assert status(registry, s.id) == "idle"


async def test_sweep_leaves_sessions_waiting_on_someone_alone(registry, harness):
    s = registry.create_session(ME, harness="fake")
    registry.store.set_status(s.id, "needs-me")
    registry.store.enqueue(
        Message(id="m1", session_id=s.id, role="user", created_at=now(), parts=[text("go")])
    )

    registry.sweep()
    await registry.idle()

    assert status(registry, s.id) == "needs-me"
    assert harness.turns == []
    assert registry.store.sessions_with_mail() == [s.id]


async def test_sweep_leaves_closed_sessions_alone(registry, harness):
    s = registry.create_session(ME, harness="fake")
    registry.close(ME, s.id)
    registry.store.enqueue(
        Message(id="m1", session_id=s.id, role="user", created_at=now(), parts=[text("go")])
    )

    registry.sweep()
    await registry.idle()

    assert status(registry, s.id) == "done"
    assert harness.turns == []


def test_the_sweeper_stops_with_the_app(registry):
    with TestClient(create_app(registry)):
        assert registry._sweeping is not None and not registry._sweeping.done()
    assert registry._sweeping.done()
