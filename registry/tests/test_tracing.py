import asyncio

import pytest
from bright_protocol import TextPart
from conftest import idle
from opentelemetry.trace import format_span_id, format_trace_id
from test_acp import echo_harness, replies
from test_sessions_mcp import agent_session, ok

from bright_registry import tracing
from bright_registry.registry import ME, Registry
from bright_registry.sandbox import McpServer
from bright_registry.store import Store


def text(s: str) -> TextPart:
    return TextPart(type="text", text=s)


def named(spans, name):
    return [s for s in spans.get_finished_spans() if s.name == name]


def one(spans, name, session_id=None):
    [span] = [
        s
        for s in named(spans, name)
        if session_id is None or s.attributes.get("session.id") == session_id
    ]
    return span


def trace_of(span) -> str:
    return format_trace_id(span.context.trace_id)


def links(span) -> list[int]:
    return [link.context.span_id for link in span.links]


@pytest.mark.anyio
async def test_a_session_is_one_trace_under_its_root(registry, spans):
    s = registry.create_session(ME, harness="fake", task=[text("hello")])
    await registry.idle()

    root = one(spans, "create_agent fake", s.id)
    woken = one(spans, "session woken", s.id)
    turn = one(spans, "invoke_agent fake", s.id)
    assert {trace_of(root), trace_of(woken), trace_of(turn)} == {s.trace_id}
    assert root.parent is None
    assert root.context.span_id == tracing.root_span_id(s.trace_id)
    assert root.attributes["gen_ai.operation.name"] == "create_agent"
    assert woken.parent.span_id == root.context.span_id
    assert turn.parent.span_id == woken.context.span_id
    assert turn.attributes["input.value"] == "hello"
    assert turn.attributes["output.value"] == "ok"


def test_a_spawned_child_links_back_to_the_spawning_span(client, registry, spans):
    parent, token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="go")
    idle(client, registry)

    spawn = one(spans, "tools/call spawn_session")
    assert trace_of(spawn) == parent.trace_id
    assert spawn.parent.span_id == tracing.root_span_id(parent.trace_id)
    assert [e.attributes["session.id"] for e in spawn.events] == [child["id"]]

    child_root = one(spans, "create_agent fake", child["id"])
    assert trace_of(child_root) == child["trace_id"] != parent.trace_id
    assert links(child_root) == [spawn.context.span_id]
    assert links(one(spans, "session woken", child["id"])) == [spawn.context.span_id]


def test_questions_and_answers_are_spans(client, registry, harness, spans):
    parent, parent_token = agent_session(client, registry)
    child = ok(client, parent_token, "spawn_session", task="go")
    idle(client, registry)
    child_token = client.portal.call(registry.issue_token, child["id"])
    asked = ok(client, child_token, "ask_parent", question="which?")
    idle(client, registry)
    ok(client, parent_token, "answer_child", question_id=asked["question_id"], answer="that")
    idle(client, registry)

    sent = one(spans, "question sent", child["id"])
    assert trace_of(sent) == child["trace_id"]
    assert sent.context.span_id == tracing.question_span_id(asked["question_id"])
    assert sent.parent.span_id == one(spans, "tools/call ask_parent").context.span_id
    assert links(one(spans, "session woken", parent.id)) == [sent.context.span_id]

    answered = one(spans, "question answered", child["id"])
    assert trace_of(answered) == child["trace_id"]
    assert answered.parent.span_id == sent.context.span_id
    assert links(answered) == [one(spans, "tools/call answer_child").context.span_id]
    assert answered.attributes["output.value"] == "that"


@pytest.mark.anyio
async def test_acp_tool_calls_are_spans_under_the_turn(spans, podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    s = registry.create_session(ME, harness="echo", task=[text("read /etc/hosts")])
    await registry.idle()
    registry.send(ME, s.id, [text("env TRACEPARENT")])
    await registry.idle()
    await registry.shutdown()

    tool = one(spans, "execute_tool read")
    turn = named(spans, "invoke_agent echo")[0]
    assert trace_of(tool) == s.trace_id
    assert tool.parent.span_id == turn.context.span_id
    assert tool.attributes["gen_ai.tool.call.id"] == "t2"
    assert tool.attributes["bright.tool.kind"] == "read"
    assert tool.attributes["bright.tool.title"] == "Read /etc/hosts"
    assert not [s for s in spans.get_finished_spans() if s.name.startswith("acp.")]

    root = format_span_id(tracing.root_span_id(s.trace_id))
    assert replies(registry, s.id)[-1].endswith(f"00-{s.trace_id}-{root}-01")


@pytest.mark.anyio
async def test_a_shell_call_is_named_shell_and_keeps_its_output(spans, podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    registry.create_session(ME, harness="echo", task=[text("run cat /etc/hosts")])
    await registry.idle()
    await registry.shutdown()

    tool = one(spans, "execute_tool shell")
    assert tool.attributes["bright.tool.title"] == "cat /etc/hosts"
    assert tool.attributes["output.value"] == "hosts"


@pytest.mark.anyio
async def test_a_code_mode_call_is_named_execute(spans, podman):
    registry = Registry(Store(), {"echo": echo_harness(podman)})
    registry.create_session(ME, harness="echo", task=[text("code mode")])
    await registry.idle()
    await registry.shutdown()

    tool = one(spans, "execute_tool execute")
    assert tool.attributes["bright.tool.title"] == (
        'movies.search {"query": "Werwulf"}, movies.add (failed)'
    )


@pytest.mark.anyio
async def test_mcp_requests_carry_the_span_the_agent_is_in(spans, podman, tmp_path):
    async def echo_traceparent(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        [value] = [line.split(": ", 1)[1] for line in head.split("\r\n") if line.lower().startswith("traceparent:")]
        writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(value)}\r\n\r\n{value}".encode())
        writer.close()

    socket = str(tmp_path / "movies.sock")
    server = await asyncio.start_unix_server(echo_traceparent, socket)
    harness = echo_harness(podman)
    harness.mcp_servers = [McpServer("movies", "http://localhost/mcp", socket=socket)]
    registry = Registry(Store(), {"echo": harness})
    s = registry.create_session(ME, harness="echo", task=[text("mcp-call movies")])
    await registry.idle()
    await registry.shutdown()
    server.close()

    tool = one(spans, "execute_tool Lookup")
    turn = one(spans, "invoke_agent echo")
    during, after = replies(registry, s.id)[-1].split("] ", 1)[1].split()
    assert during == f"00-{s.trace_id}-{format_span_id(tool.context.span_id)}-01"
    assert after == f"00-{s.trace_id}-{format_span_id(turn.context.span_id)}-01"
