import asyncio
import json
import sys
from pathlib import Path

import pytest
from bright_protocol import MessageEvent, SessionEvent, TextPart, ToolCallEvent

from bright_registry.acp import AcpHarness
from bright_registry.harness import message_text
from bright_registry.registry import INTERRUPTED, ME, QUEUED, Registry
from bright_registry.sandbox import McpServer, Podman, Sandbox, SandboxSpec
from bright_registry.store import Store

pytestmark = pytest.mark.anyio

ECHO_AGENT = str(Path(__file__).parent / "echo_agent.py")
SESSIONS = "[sessions:http://127.0.0.1:3128/mcp-sessions]"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def echo_harness(podman: Podman) -> AcpHarness:
    return AcpHarness(
        command=sys.executable,
        sandbox=Sandbox(SandboxSpec(image="localhost/bright-agent:latest"), podman),
        args=[ECHO_AGENT],
        sessions_mcp_url="http://registry.test/mcp",
    )


def replies(registry: Registry, session_id: str) -> list[str]:
    return [
        message_text(e.message)
        for e in registry.transcript(session_id)
        if e.message.role.root == "agent"
    ]


async def test_drives_an_acp_agent_with_the_sessions_mcp_server(tmp_path, podman):
    db = tmp_path / "registry.db"
    registry = Registry(Store(db), {"echo": echo_harness(podman)})
    s = registry.create_session(
        ME, harness="echo", task=[TextPart(type="text", text="hello")]
    )
    await registry.idle()
    registry.send(ME, s.id, [TextPart(type="text", text="again")])
    await registry.idle()

    assert replies(registry, s.id) == [f"{SESSIONS} hello", f"{SESSIONS} again"]
    assert registry.session(s.id).status.root == "idle"
    await registry.shutdown()

    restarted = Registry(Store(db), {"echo": echo_harness(podman)})
    restarted.send(ME, s.id, [TextPart(type="text", text="after restart")])
    await restarted.idle()
    await restarted.shutdown()

    last = replies(restarted, s.id)[-1]
    assert "Transcript of this session so far" in last
    assert "[user] hello" in last and f"[agent] {SESSIONS} again" in last
    assert last.endswith(" / after restart")


async def test_streams_tool_calls(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    with registry.bus.subscribe() as live:
        registry.send(ME, s.id, [TextPart(type="text", text="read notes.md")])
        await registry.idle()
        calls = []
        while len(calls) < 2:
            if isinstance(event := await anext(live), ToolCallEvent):
                calls.append(event.model_dump(exclude_unset=True))
    await registry.shutdown()

    start = {"type": "tool-call", "session_id": s.id, "tool_call_id": "t2"}
    assert calls == [
        {**start, "title": "Read notes.md", "kind": "read", "status": "in-progress", "paths": ["notes.md"]},
        {**start, "status": "completed"},
    ]
    assert all(e.message.parts[0].root.type == "text" for e in registry.transcript(s.id))


async def test_a_code_mode_tool_call_is_titled_by_the_tools_its_script_called(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    with registry.bus.subscribe() as live:
        registry.send(ME, s.id, [TextPart(type="text", text="code mode")])
        await registry.idle()
        calls = []
        while len(calls) < 2:
            if isinstance(event := await anext(live), ToolCallEvent):
                calls.append(event.model_dump(exclude_unset=True))
    await registry.shutdown()

    assert calls[0]["title"] == "return await movies.search({query: 'Werwulf'})"
    assert calls[1]["title"] == 'movies.search {"query": "Werwulf"}, movies.add (failed)'


async def test_asks_me_to_approve_a_permission_request(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    with registry.bus.subscribe() as live:
        registry.send(ME, s.id, [TextPart(type="text", text="may I rm -rf build")])
        async for event in live:
            if isinstance(event, MessageEvent) and event.message.parts[0].root.type == "approval":
                approval = event.message.parts[0].root
                break
    assert approval.action == "rm -rf build" and approval.decision is None
    assert approval.tool_call_id == "t1"
    assert registry.session(s.id).status.root == "needs-me"

    registry.decide(s.id, approval.approval_id, "denied")
    await registry.idle()

    assert replies(registry, s.id)[-1] == f"{SESSIONS} no"
    assert registry.session(s.id).status.root == "idle"
    await registry.shutdown()


async def asked(registry: Registry, session_id: str, text: str):
    with registry.bus.subscribe() as live:
        registry.send(ME, session_id, [TextPart(type="text", text=text)])
        async with asyncio.timeout(10):
            async for event in live:
                parts = getattr(event, "message", None) and event.message.parts
                if parts and parts[0].root.type == "question":
                    return parts[0].root


@pytest.mark.parametrize(
    ("answer", "content"),
    [
        ("werwulf", {"film": "id-Werwulf"}),
        ("Something else", {"film_custom": "Something else"}),
    ],
)
async def test_an_agent_question_form_asks_me_mid_turn(answer, content, podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    q = await asked(registry, s.id, "pick Werwulf,Werewolves")
    assert q.text == "Which film?\n\nWhich film should I add?"
    assert q.options == ["Werwulf", "Werewolves"]
    assert registry.session(s.id).status.root == "needs-me"

    registry.answer(ME, q.question_id, answer)
    await registry.idle()

    assert json.loads(replies(registry, s.id)[-1].split("] ", 1)[1]) == {
        "action": "accept",
        "content": content,
    }
    [_, question, answered, _] = [e.message for e in registry.transcript(s.id)]
    assert question.parts[0].root.type == "question"
    assert answered.parts[0].root.text == answer
    assert registry.session(s.id).status.root == "idle"
    await registry.shutdown()


async def test_halt_drops_an_unanswered_agent_question(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    q = await asked(registry, s.id, "pick Werwulf")
    await registry.halt(s.id)
    await registry.idle()

    assert replies(registry, s.id)[-1].endswith('{"action": "cancel", "content": null}')
    assert registry.store.get_question(q.question_id) is None
    assert registry.session(s.id).status.root == "idle"
    await registry.shutdown()


async def test_halt_cancels_the_agent_turn(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    with registry.bus.subscribe() as live:
        registry.send(ME, s.id, [TextPart(type="text", text="wait")])
        async for event in live:
            if getattr(event, "text", None) == "partial":
                break
    await registry.halt(s.id)
    await registry.idle()

    assert replies(registry, s.id) == ["partial"]
    assert registry.session(s.id).status.root == "idle"
    await registry.shutdown()


async def test_a_turn_cut_off_without_a_reply_is_re_run(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="cut off")])
    await registry.idle()

    assert replies(registry, s.id) == []
    assert registry.session(s.id).status.root == "idle"

    # The cut-off turn's mail is kept, so a sweep re-runs the turn.
    registry.sweep()
    await registry.idle()

    assert replies(registry, s.id) == [f"{SESSIONS} cut off"]
    assert registry.session(s.id).status.root == "idle"
    await registry.shutdown()


async def test_a_halted_turn_is_not_re_run(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="wait")])
    with registry.bus.subscribe() as live:
        async for event in live:
            if getattr(event, "text", None) == "partial":
                break
    await registry.halt(s.id)
    await registry.idle()

    assert replies(registry, s.id) == ["partial"]
    registry.sweep()
    await registry.idle()

    # The user stopped the turn, so its mail is acked and nothing re-runs it.
    assert replies(registry, s.id) == ["partial"]
    await registry.shutdown()


async def test_mail_sent_mid_turn_is_marked_as_sent_mid_turn(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    with registry.bus.subscribe() as live:
        registry.send(ME, s.id, [TextPart(type="text", text="sleep")])
        async for event in live:
            if isinstance(event, SessionEvent) and event.session.status.root == "working":
                break
    registry.send(ME, s.id, [TextPart(type="text", text="hi")])
    await registry.idle()
    await registry.shutdown()

    assert replies(registry, s.id)[-1] == f"{SESSIONS} {QUEUED} / hi"


async def test_mail_that_halted_a_turn_is_marked_as_an_interruption(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo")
    with registry.bus.subscribe() as live:
        registry.send(ME, s.id, [TextPart(type="text", text="wait")])
        async for event in live:
            if getattr(event, "text", None) == "partial":
                break
    registry.send(ME, s.id, [TextPart(type="text", text="hi")])
    await registry.halt(s.id)
    await registry.idle()

    assert replies(registry, s.id)[-1] == f"{SESSIONS} {INTERRUPTED} / hi"
    await registry.shutdown()


async def test_halting_while_the_agent_starts_still_stops_the_turn(podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    with registry.bus.subscribe() as live:
        s = registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="wait")])
        async for event in live:
            if isinstance(event, SessionEvent) and event.session.status.root == "working":
                break
    registry.send(ME, s.id, [TextPart(type="text", text="hi")])
    await registry.halt(s.id)
    await asyncio.wait_for(registry.idle(), 10)

    assert replies(registry, s.id)[-1] == f"{SESSIONS} {INTERRUPTED} / hi"
    await registry.shutdown()


async def test_gives_the_agent_configured_mcp_servers_through_its_proxy(podman):
    harness = echo_harness(podman)
    harness.mcp_servers = [McpServer("movies", "http://localhost/mcp", socket="/run/bright-mcp/movies.sock")]
    registry = Registry(Store(), {"echo": harness})
    s = registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="hi")])
    await registry.idle()
    await registry.shutdown()

    assert replies(registry, s.id) == [
        "[movies:http://127.0.0.1:3128/mcp-movies,sessions:http://127.0.0.1:3128/mcp-sessions] hi"
    ]


async def test_instructions_open_each_agent_session(tmp_path, podman):
    db = tmp_path / "registry.db"
    harness = echo_harness(podman)
    harness.instructions = "Recall first."
    registry = Registry(Store(db), {"echo": harness})
    s = registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="hi")])
    await registry.idle()
    registry.send(ME, s.id, [TextPart(type="text", text="again")])
    await registry.idle()
    await registry.shutdown()

    restarted_harness = echo_harness(podman)
    restarted_harness.instructions = "Recall first."
    restarted = Registry(Store(db), {"echo": restarted_harness})
    restarted.send(ME, s.id, [TextPart(type="text", text="after restart")])
    await restarted.idle()
    await restarted.shutdown()

    first, second, third = replies(restarted, s.id)
    assert first == f"{SESSIONS} Recall first. / hi"
    assert second == f"{SESSIONS} again"
    assert third.startswith(f"{SESSIONS} Recall first. / Transcript of this session")
