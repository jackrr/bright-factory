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


def traceparent_of(span) -> str:
    """The traceparent the SDK propagates for this span. The propagator injects
    only live spans, and exported ReadableSpans are not instances of the API's
    Span, so build the W3C header from the span's own context instead."""
    sc = span.context
    return f"00-{format_trace_id(sc.trace_id)}-{format_span_id(sc.span_id)}-{sc.trace_flags:02x}"


def links(span) -> list[int]:
    return [link.context.span_id for link in span.links]


@pytest.mark.anyio
async def test_each_turn_is_its_own_trace_rooted_at_invoke_agent(registry, spans):
    s = registry.create_session(ME, harness="fake", task=[text("hello")])
    assert s.trace_id is None
    await registry.idle()

    turn = one(spans, "invoke_agent fake", s.id)
    s = registry.session(s.id)
    assert trace_of(turn) == s.trace_id
    assert turn.parent is None
    assert turn.context.span_id == tracing.root_span_id(s.trace_id)
    assert turn.attributes["gen_ai.operation.name"] == "invoke_agent"
    assert turn.attributes["input.value"] == "hello"
    assert turn.attributes["output.value"] == "ok"
    assert turn.attributes["session.id"] == s.id


@pytest.mark.anyio
async def test_each_turn_gets_a_fresh_trace(registry, spans):
    s = registry.create_session(ME, harness="fake", task=[text("hello")])
    await registry.idle()
    registry.send(ME, s.id, [text("again")])
    await registry.idle()

    [first, second] = named(spans, "invoke_agent fake")
    assert trace_of(first) != trace_of(second)
    assert second.parent is None
    assert second.context.span_id == tracing.root_span_id(trace_of(second))
    assert registry.session(s.id).trace_id == trace_of(second)


def test_a_spawned_child_links_back_to_the_spawning_span(client, registry, spans):
    parent, token = agent_session(client, registry)
    child = ok(client, token, "spawn_session", task="go")
    idle(client, registry)

    spawn = one(spans, "tools/call spawn_session")
    assert [e.attributes["session.id"] for e in spawn.events] == [child["id"]]

    child_turn = one(spans, "invoke_agent fake", child["id"])
    assert trace_of(child_turn) == registry.session(child["id"]).trace_id
    assert links(child_turn) == [spawn.context.span_id]


def test_questions_and_answers_are_spans(client, registry, harness, spans):
    parent, parent_token = agent_session(client, registry)
    child = ok(client, parent_token, "spawn_session", task="go")
    idle(client, registry)
    child_token = client.portal.call(registry.issue_token, child["id"])
    asked = ok(client, child_token, "ask_parent", question="which?")
    idle(client, registry)
    child_trace = registry.session(child["id"]).trace_id
    ok(client, parent_token, "answer_child", question_id=asked["question_id"], answer="that")
    idle(client, registry)

    sent = one(spans, "question sent", child["id"])
    assert trace_of(sent) == child_trace
    assert sent.context.span_id == tracing.question_span_id(asked["question_id"])
    assert sent.parent.span_id == one(spans, "tools/call ask_parent").context.span_id

    # The question's wake links the parent's turn to the question's span.
    parent_turn = one(spans, "invoke_agent fake", parent.id)
    assert links(parent_turn) == [sent.context.span_id]

    answered = one(spans, "question answered", child["id"])
    assert trace_of(answered) == child_trace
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

    [first, second] = named(spans, "invoke_agent echo")
    tool = one(spans, "execute_tool read")
    assert trace_of(tool) == trace_of(first)
    assert tool.parent.span_id == first.context.span_id
    assert tool.attributes["gen_ai.tool.call.id"] == "t2"
    assert tool.attributes["bright.tool.kind"] == "read"
    assert tool.attributes["bright.tool.title"] == "Read /etc/hosts"
    assert not [s for s in spans.get_finished_spans() if s.name.startswith("acp.")]

    # The agent's TRACEPARENT names the trace it was started in, the first turn's.
    assert replies(registry, s.id)[-1].endswith(traceparent_of(first))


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
    assert during == traceparent_of(tool)
    assert after == traceparent_of(turn)
