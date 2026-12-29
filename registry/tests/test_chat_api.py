import asyncio
import base64
import json
from functools import partial

import pytest
from bright_protocol import (
    MessageEvent,
    ReadEvent,
    SessionEvent,
    TextDeltaEvent,
    ToolCallEvent,
)
from conftest import TOKEN, idle
from fastapi.testclient import TestClient
from test_registry import text

from bright_registry.chat_api import session_events
from bright_registry.main import create_app, main
from bright_registry.registry import ME, Registry
from bright_registry.store import Store


def on_loop(client, fn, *args, **kwargs):
    return client.portal.call(partial(fn, *args, **kwargs))


def say(s: str) -> dict:
    return {"parts": [{"type": "text", "text": s}]}


# A 1x1 PNG, the smallest real image there is.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def texts(client, session_id) -> list[str]:
    events = client.get(f"/api/v1/sessions/{session_id}/transcript").json()["events"]
    return [e["message"]["parts"][0]["text"] for e in events]


def test_needs_a_device_token(client):
    assert client.get("/api/v1/inbox", headers={"Authorization": ""}).status_code == 401
    assert (
        client.get("/api/v1/inbox", headers={"Authorization": "Bearer nope"}).status_code
        == 401
    )
    assert client.get("/healthz", headers={"Authorization": ""}).status_code == 200


def test_start_a_conversation_with_the_assistant(client, registry):
    r = client.post("/api/v1/sessions", json=say("hello"))
    assert r.status_code == 201
    session = r.json()
    assert session["harness"] == "assistant"
    assert session["parent_id"] is None
    assert session.get("trace_id") is None
    idle(client, registry)

    assert client.get(f"/api/v1/sessions/{session['id']}").json()["session"]["trace_id"]
    assert texts(client, session["id"]) == ["hello", "ok"]
    first = client.get(f"/api/v1/sessions/{session['id']}/transcript").json()["events"][0]
    assert "sender_id" not in first["message"]


def test_lists_harnesses_with_the_default(client):
    assert client.get("/api/v1/harnesses").json() == {
        "harnesses": ["assistant", "fake", "other"],
        "default": "assistant",
    }


def test_start_on_the_configured_default_harness(harness):
    store = Store()
    store.add_device("laptop", TOKEN)
    registry = Registry(store, {"claude-code": harness, "other": harness}, "other")
    with TestClient(create_app(registry), headers={"Authorization": f"Bearer {TOKEN}"}) as c:
        assert c.get("/api/v1/harnesses").json()["default"] == "other"
        assert c.post("/api/v1/sessions", json={}).json()["harness"] == "other"
        assert (
            c.post("/api/v1/sessions", json={"harness": "claude-code"}).json()["harness"]
            == "claude-code"
        )


def test_start_without_harnesses():
    store = Store()
    store.add_device("laptop", TOKEN)
    with TestClient(
        create_app(Registry(store, {})), headers={"Authorization": f"Bearer {TOKEN}"}
    ) as c:
        assert c.get("/api/v1/harnesses").json() == {"harnesses": [], "default": None}
        r = c.post("/api/v1/sessions", json={})
        assert r.status_code == 400 and r.json()["detail"] == "no harness is configured"


def test_tracing_gives_the_trace_ui(client):
    assert client.get("/api/v1/tracing").json() == {"ui_url": None}
    store = Store()
    store.add_device("laptop", TOKEN)
    app = create_app(Registry(store, {}), trace_ui_url="http://phoenix:6006")
    with TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}) as c:
        assert c.get("/api/v1/tracing").json() == {"ui_url": "http://phoenix:6006"}


def test_unknown_harness_and_session(client):
    assert client.post("/api/v1/sessions", json={"harness": "nope"}).status_code == 400
    assert client.get("/api/v1/sessions/nope").status_code == 404
    assert client.post("/api/v1/sessions/nope/messages", json=say("x")).status_code == 404


def test_transcript_replays_from_an_offset(client, registry):
    sid = client.post("/api/v1/sessions", json=say("one")).json()["id"]
    idle(client, registry)
    client.post(f"/api/v1/sessions/{sid}/messages", json=say("two"))
    idle(client, registry)

    events = client.get(f"/api/v1/sessions/{sid}/transcript").json()["events"]
    after = events[1]["seq"]
    replay = client.get(f"/api/v1/sessions/{sid}/transcript", params={"after": after})
    assert [e["message"]["parts"][0]["text"] for e in replay.json()["events"]] == [
        "two",
        "ok",
    ]


def test_send_reports_queued_while_mid_turn(client, registry, harness):
    gate = asyncio.Event()

    async def slow(turn):
        await gate.wait()

    sid = client.post("/api/v1/sessions", json={}).json()["id"]
    harness.behavior[sid] = slow
    first = client.post(f"/api/v1/sessions/{sid}/messages", json=say("first")).json()
    second = client.post(f"/api/v1/sessions/{sid}/messages", json=say("second")).json()
    client.portal.call(gate.set)
    idle(client, registry)

    assert first["queued"] is False and second["queued"] is True
    assert second["message"]["parts"] == [{"type": "text", "text": "second"}]
    assert harness.prompts(sid)[1] == ["second"]


def test_attach_a_photo(client, registry, harness):
    sid = client.post("/api/v1/sessions", json=say("hello")).json()["id"]
    idle(client, registry)

    r = client.post(
        f"/api/v1/sessions/{sid}/photo",
        files={"file": ("cat.png", PNG, "image/png")},
        data={"text": "look"},
    )
    assert r.status_code == 200
    parts = r.json()["message"]["parts"]
    assert parts[0] == {"type": "text", "text": "look"}
    assert parts[1]["type"] == "file"
    assert parts[1]["name"] == "cat.png"
    assert parts[1]["media_type"] == "image/png"
    url = parts[1]["url"]
    assert url.startswith("/api/v1/photos/")

    got = client.get(url)
    assert got.status_code == 200
    assert got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert client.get(url, headers={"Authorization": ""}).status_code == 401

    idle(client, registry)
    assert harness.prompts(sid)[1] == [f"look\n\nFile cat.png <{url}>"]


def test_a_photo_on_its_own(client, registry):
    sid = client.post("/api/v1/sessions", json={}).json()["id"]
    r = client.post(
        f"/api/v1/sessions/{sid}/photo", files={"file": ("cat.png", PNG, "image/png")}
    )
    assert r.status_code == 200
    parts = r.json()["message"]["parts"]
    assert len(parts) == 1
    assert parts[0]["type"] == "file"
    assert parts[0]["name"] == "cat.png"


def test_photo_upload_rejects_what_is_not_a_photo(client, monkeypatch):
    sid = client.post("/api/v1/sessions", json={}).json()["id"]
    not_image = client.post(
        f"/api/v1/sessions/{sid}/photo",
        files={"file": ("notes.txt", b"hi", "text/plain")},
    )
    assert not_image.status_code == 400
    empty = client.post(
        f"/api/v1/sessions/{sid}/photo", files={"file": ("empty.png", b"", "image/png")}
    )
    assert empty.status_code == 400
    monkeypatch.setattr("bright_registry.chat_api.MAX_PHOTO_BYTES", len(PNG) - 1)
    too_big = client.post(
        f"/api/v1/sessions/{sid}/photo", files={"file": ("big.png", PNG, "image/png")}
    )
    assert too_big.status_code == 413
    assert client.post(
        "/api/v1/sessions/nope/photo", files={"file": ("a.png", PNG, "image/png")}
    ).status_code == 404
    assert client.get("/api/v1/photos/nope").status_code == 404


def test_answer_a_question_that_needs_me(client, registry, harness):
    top = on_loop(client, registry.create_session, ME, harness="fake")
    other = on_loop(client, registry.create_session, ME, harness="fake")
    qid = on_loop(client, registry.ask_parent, top.id, "ok to buy?")
    assert client.get("/api/v1/inbox").json()["conversations"][0]["session"]["id"] == top.id

    wrong = client.post(
        f"/api/v1/sessions/{other.id}/messages", json={**say("yes"), "question_id": qid}
    )
    assert wrong.status_code == 400
    r = client.post(
        f"/api/v1/sessions/{top.id}/messages", json={**say("yes"), "question_id": qid}
    )
    assert r.json()["message"]["parts"] == [
        {"type": "answer", "question_id": qid, "text": "yes"}
    ]
    idle(client, registry)
    assert harness.prompts(top.id) == [[f"Answer to your question {qid}: yes"]]


def test_approve_a_pending_action(client, registry, harness):
    decisions = []

    async def asks(turn):
        decisions.append(await turn.request_approval("rm -rf build", "t1"))
        turn.emit([text("ok")])

    sid = client.post("/api/v1/sessions", json={}).json()["id"]
    harness.behavior[sid] = asks
    client.post(f"/api/v1/sessions/{sid}/messages", json=say("clean up"))
    on_loop(client, asyncio.sleep, 0)

    assert client.get("/api/v1/inbox").json()["conversations"][0]["session"]["status"] == "needs-me"
    request = client.get(f"/api/v1/sessions/{sid}/transcript").json()["events"][-1]["message"]
    approval = request["parts"][0]
    assert approval["type"] == "approval" and approval["action"] == "rm -rf build"
    assert approval["tool_call_id"] == "t1"
    assert "decision" not in approval

    path = f"/api/v1/sessions/{sid}/approvals/{approval['approval_id']}"
    assert client.post(f"/api/v1/sessions/{sid}/approvals/nope", json={"decision": "approved"}).status_code == 404
    assert client.post(path, json={"decision": "maybe"}).status_code == 422
    r = client.post(path, json={"decision": "approved"})
    assert r.json()["parts"] == [{**approval, "decision": "approved"}]
    assert "sender_id" not in r.json()
    idle(client, registry)

    assert decisions == [True]
    assert client.get(f"/api/v1/sessions/{sid}").json()["session"]["status"] == "idle"
    assert client.post(path, json={"decision": "denied"}).status_code == 404


def test_attach_to_a_child(client, registry, harness):
    top = on_loop(client, registry.create_session, ME, harness="fake")
    child = on_loop(client, registry.create_session, top.id, harness="fake")

    convo = client.get(f"/api/v1/sessions/{top.id}").json()
    assert [s["id"] for s in convo["tree"]] == [child.id]
    client.post(f"/api/v1/sessions/{child.id}/messages", json=say("stepping in"))
    idle(client, registry)
    assert harness.prompts(child.id) == [["stepping in"]]
    assert harness.prompts(top.id) == []


def test_inbox_order_and_unread(client, registry, harness):
    gate = asyncio.Event()

    async def slow(turn):
        await gate.wait()

    done = on_loop(client, registry.create_session, ME, harness="fake")
    on_loop(client, registry.close, ME, done.id)
    replied = client.post("/api/v1/sessions", json=say("hi")).json()["id"]
    idle(client, registry)
    busy = on_loop(client, registry.create_session, ME, harness="fake")
    harness.behavior[busy.id] = slow
    client.post(f"/api/v1/sessions/{busy.id}/messages", json=say("go"))
    parent = on_loop(client, registry.create_session, ME, harness="fake")
    child = on_loop(client, registry.create_session, parent.id, harness="fake")
    on_loop(client, registry.close, ME, parent.id)
    on_loop(client, registry.ask_parent, child.id, "anyone?")

    convos = client.get("/api/v1/inbox").json()["conversations"]
    assert [c["session"]["id"] for c in convos] == [parent.id, busy.id, replied, done.id]
    assert [c["attention"] for c in convos] == ["needs-me", "working", "done", "done"]
    by_id = {c["session"]["id"]: c for c in convos}
    assert by_id[replied]["unread"] is True
    assert by_id[busy.id]["unread"] is False

    seq = by_id[replied]["last_seq"]
    assert client.post(f"/api/v1/sessions/{replied}/read", json={"seq": seq}).status_code == 204
    client.post(f"/api/v1/sessions/{replied}/read", json={"seq": 0})
    again = client.get(f"/api/v1/sessions/{replied}").json()
    assert again["unread"] is False and again["read_seq"] == seq

    client.portal.call(gate.set)
    idle(client, registry)


def test_replying_reads_the_conversation(client, registry, harness):
    async def asks(turn):
        await turn.request_approval("deploy", None)

    sid = client.post("/api/v1/sessions", json=say("hi")).json()["id"]
    idle(client, registry)
    before = client.get(f"/api/v1/sessions/{sid}").json()
    assert before["unread"] is True

    client.post(f"/api/v1/sessions/{sid}/messages", json=say("thanks"))
    assert client.get(f"/api/v1/sessions/{sid}").json()["read_seq"] >= before["last_seq"]
    idle(client, registry)

    harness.behavior[sid] = asks
    client.post(f"/api/v1/sessions/{sid}/messages", json=say("ship it"))
    on_loop(client, asyncio.sleep, 0)
    convo = client.get(f"/api/v1/sessions/{sid}").json()
    assert convo["attention"] == "needs-me" and convo["unread"] is True
    approval = client.get(f"/api/v1/sessions/{sid}/transcript").json()["events"][-1]
    approval_id = approval["message"]["parts"][0]["approval_id"]
    client.post(f"/api/v1/sessions/{sid}/approvals/{approval_id}", json={"decision": "approved"})
    convo = client.get(f"/api/v1/sessions/{sid}").json()
    assert convo["unread"] is False and convo["read_seq"] == convo["last_seq"]
    idle(client, registry)


def test_stream_sends_message_events_with_seq_ids(client, registry):
    sid = client.post("/api/v1/sessions", json=say("hello")).json()["id"]
    idle(client, registry)

    with client.stream("GET", f"/api/v1/sessions/{sid}/stream") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        lines = []
        for line in r.iter_lines():
            lines.append(line)
            if len(lines) == 6:
                break

    assert lines[0] == "event: message"
    data = json.loads(lines[1].removeprefix("data: "))
    assert lines[2] == f"id: {data['seq']}"
    assert data["message"]["parts"] == [{"type": "text", "text": "hello"}]

    resume = {"Last-Event-ID": str(data["seq"])}
    with client.stream("GET", f"/api/v1/sessions/{sid}/stream", headers=resume) as r:
        lines = r.iter_lines()
        assert next(lines) == "event: message"
        assert json.loads(next(lines).removeprefix("data: "))["message"]["parts"][0]["text"] == "ok"


@pytest.mark.anyio
async def test_stream_replays_then_follows_live(registry, harness):
    async def streaming(turn):
        turn.emit_delta("o")
        turn.emit_delta("k")
        turn.emit_tool_call(
            ToolCallEvent(type="tool-call", session_id=turn.session.id, tool_call_id="t1")
        )
        turn.emit([text("ok")])

    s = registry.create_session(ME, harness="fake", task=[text("one")])
    child = registry.create_session(s.id, harness="fake")
    other = registry.create_session(ME, harness="fake")
    await registry.idle()
    harness.behavior[s.id] = streaming
    first_seq = registry.transcript(s.id)[0].seq

    events = session_events(registry, s.id, after=first_seq)
    replayed = await anext(events)
    assert isinstance(replayed, MessageEvent) and replayed.message.parts[0].root.text == "ok"

    registry.send(ME, other.id, [text("elsewhere")])
    registry.send(ME, s.id, [text("two")])
    registry.close(s.id, child.id)
    await registry.idle()
    seen = [await anext(events) for _ in range(8)]
    await events.aclose()

    def show(e):
        match e:
            case MessageEvent():
                return e.message.parts[0].root.text
            case SessionEvent():
                return (e.session.id == child.id, e.session.status.root)
            case TextDeltaEvent():
                return f"delta {e.text}"
            case ToolCallEvent():
                return f"tool {e.tool_call_id}"

    assert [show(e) for e in seen] == [
        (True, "done"),
        "two",
        (False, "working"),
        "delta o",
        "delta k",
        "tool t1",
        "ok",
        (False, "idle"),
    ]


@pytest.mark.anyio
async def test_mark_read_reaches_every_device(registry):
    s = registry.create_session(ME, harness="fake", task=[text("hi")])
    await registry.idle()
    seq = registry.transcript(s.id)[-1].seq
    events = session_events(registry, s.id, after=seq - 1)
    assert isinstance(await anext(events), MessageEvent)
    with registry.bus.subscribe() as everything:
        registry.mark_read(s.id, seq)
        registry.mark_read(s.id, 0)
        assert await anext(events) == ReadEvent(type="read", session_id=s.id, seq=seq)
        assert await anext(events) == ReadEvent(type="read", session_id=s.id, seq=seq)
        assert await anext(everything) == ReadEvent(type="read", session_id=s.id, seq=seq)
    await events.aclose()


def test_device_cli(tmp_path, monkeypatch, capsys):
    db = tmp_path / "registry.db"
    cfg = tmp_path / "registry.toml"
    cfg.write_text(f'db = "{db}"\n')
    monkeypatch.setenv("BRIGHT_REGISTRY_CONFIG", str(cfg))

    main(["add-device", "phone"])
    token = capsys.readouterr().out.strip()
    with pytest.raises(SystemExit):
        main(["add-device", "phone"])
    main(["devices"])
    assert capsys.readouterr().out.strip() == "phone"
    assert Store(db).token_device(token) == "phone"

    main(["revoke-device", "phone"])
    assert Store(db).token_device(token) is None
    with pytest.raises(SystemExit):
        main(["revoke-device", "phone"])


def test_halt_stops_the_tree_and_denies_pending_approvals(client, registry, harness):
    decisions = []
    stopped = {}

    async def runs(turn):
        stopped[turn.session.id] = asyncio.Event()
        await stopped[turn.session.id].wait()
        turn.emit([text("halted")])

    async def asks(turn):
        decisions.append(await turn.request_approval("rm", None))

    async def cancel(session_id):
        harness.cancelled.append(session_id)
        if e := stopped.get(session_id):
            e.set()

    harness.cancel = cancel
    top = client.post("/api/v1/sessions", json={}).json()["id"]
    harness.behavior[top] = runs
    child = on_loop(client, registry.create_session, top, harness="fake")
    harness.behavior[child.id] = asks
    client.post(f"/api/v1/sessions/{top}/messages", json=say("go"))
    on_loop(client, registry.send, top, child.id, [text("do it")])
    on_loop(client, asyncio.sleep, 0)
    assert client.get(f"/api/v1/sessions/{child.id}").json()["session"]["status"] == "needs-me"

    assert client.post(f"/api/v1/sessions/{top}/halt").status_code == 204
    idle(client, registry)

    assert sorted(harness.cancelled) == sorted([top, child.id])
    assert decisions == [False]
    assert texts(client, top)[-1] == "halted"
    assert client.get(f"/api/v1/sessions/{top}").json()["session"]["status"] == "idle"
    assert client.post("/api/v1/sessions/nope/halt").status_code == 404


def test_archive_leaves_a_conversation_out_of_the_inbox(client, registry):
    def ids(path):
        return [c["session"]["id"] for c in client.get(path).json()["conversations"]]

    kept = client.post("/api/v1/sessions", json={}).json()["id"]
    gone = client.post("/api/v1/sessions", json={}).json()["id"]
    child = on_loop(client, registry.create_session, gone, harness="fake")

    assert client.post(f"/api/v1/sessions/{child.id}/archive").status_code == 204
    assert ids("/api/v1/inbox") == [kept]
    assert ids("/api/v1/inbox?archived=true") == [gone]
    assert client.get(f"/api/v1/sessions/{gone}").json()["archived"] is True
    assert client.get(f"/api/v1/sessions/{kept}").json()["archived"] is False

    assert client.delete(f"/api/v1/sessions/{gone}/archive").status_code == 204
    assert sorted(ids("/api/v1/inbox")) == sorted([kept, gone])
    assert ids("/api/v1/inbox?archived=true") == []


def test_a_finished_loop_session_leaves_the_inbox(client, registry):
    done = on_loop(client, registry.create_session, ME, harness="fake", origin="loop")
    failed = on_loop(client, registry.create_session, ME, harness="fake", origin="loop")
    on_loop(client, registry.close, ME, done.id)
    on_loop(client, registry.close, ME, failed.id, "failed")
    idle(client, registry)

    inbox = client.get("/api/v1/inbox").json()["conversations"]
    assert [c["session"]["id"] for c in inbox] == [failed.id]
    assert client.get(f"/api/v1/sessions/{done.id}").json()["archived"] is True
    archived = client.get("/api/v1/inbox?archived=true").json()["conversations"]
    assert [c["session"]["id"] for c in archived] == [done.id]


def test_a_conversation_names_the_loop_that_started_it(client, registry):
    mine = client.post("/api/v1/sessions", json={}).json()["id"]
    run = on_loop(client, registry.create_session, ME, harness="fake", origin="loop")
    registry.store.insert_loop_run("code-review", "acme/widgets#1", run.id, "{}")
    child = on_loop(client, registry.create_session, run.id, harness="fake")

    by_id = {c["session"]["id"]: c for c in client.get("/api/v1/inbox").json()["conversations"]}
    assert by_id[mine]["loop"] is None
    assert by_id[run.id]["loop"] == "code-review"
    assert by_id[run.id]["loop_key"] == "acme/widgets#1"
    assert by_id[mine]["loop_key"] is None
    assert client.get(f"/api/v1/sessions/{child.id}").json()["loop"] == "code-review"
