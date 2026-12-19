import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from acp.schema import EnvVariable, McpServerStdio
from bright_protocol import TextPart, ToolCallEvent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from bright_assistant import PROFILES, Checkpoints, DeepAgentHarness, GatewayChat
from bright_registry.harness import message_text
from bright_registry.registry import ME, Registry
from bright_registry.store import Store

pytestmark = pytest.mark.anyio

NAME = "assistant-test"


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeModel(BaseChatModel):
    """Answers with the queued responses in order, and records what it was sent. A
    response may be a function of the messages sent."""

    responses: list[Any]
    seen: list[list[BaseMessage]] = []
    gate: asyncio.Event | None = None

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(list(messages))
        if self.gate:
            await self.gate.wait()
        response = self.responses.pop(0)
        if callable(response):
            response = response(messages)
        return ChatResult(generations=[ChatGeneration(message=response)])


def call(name: str, args: dict, id: str = "c1") -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": id}])


def harness(tmp_path: Path, model: FakeModel, **kwargs) -> DeepAgentHarness:
    return DeepAgentHarness(
        name=NAME,
        profile=kwargs.pop("profile", PROFILES["assistant"]),
        model="fake",
        gateway=None,
        checkpoints=kwargs.pop("checkpoints", None) or Checkpoints(tmp_path / "checkpoints.db"),
        chat_model=lambda traceparent: model,
        **kwargs,
    )


def registry(h: DeepAgentHarness, store: Store | None = None) -> Registry:
    return Registry(store or Store(), {NAME: h})


def text(s: str) -> list[TextPart]:
    return [TextPart(type="text", text=s)]


def transcript(reg: Registry, session_id: str) -> list[str]:
    return [message_text(e.message) for e in reg.transcript(session_id)]


async def test_replies_and_reports_tool_calls(tmp_path):
    model = FakeModel(
        responses=[call("write_file", {"file_path": "/notes.md", "content": "hi"}), AIMessage("Saved.")]
    )
    h = harness(tmp_path, model)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("save a note"))
    await reg.idle()

    assert transcript(reg, s.id) == ["save a note", "Saved."]
    assert reg.session(s.id).status.root == "idle"
    await h.aclose()


async def test_next_turn_resumes_the_thread_from_the_checkpoint(tmp_path):
    model = FakeModel(responses=[AIMessage("First."), AIMessage("Second.")])
    h = harness(tmp_path, model)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("one"))
    await reg.idle()
    reg.send(ME, s.id, text("two"))
    await reg.idle()

    assert [m.content for m in model.seen[1] if m.type != "system"] == ["one", "First.", "two"]
    await h.aclose()


async def test_lost_checkpoint_is_seeded_from_the_transcript(tmp_path):
    store = Store()
    first = FakeModel(responses=[AIMessage("First.")])
    h = harness(tmp_path, first)
    reg = registry(h, store)
    s = reg.create_session(ME, harness=NAME, task=text("one"))
    await reg.idle()
    await h.aclose()

    second = FakeModel(responses=[AIMessage("Second.")])
    h2 = harness(tmp_path, second, checkpoints=Checkpoints(tmp_path / "other.db"))
    reg2 = registry(h2, store)
    reg2.send(ME, s.id, text("two"))
    await reg2.idle()

    assert [m.content for m in second.seen[0] if m.type != "system"] == ["one", "First.", "two"]
    await h2.aclose()


@pytest.mark.parametrize("decision", ["approved", "denied"])
async def test_gated_tools_wait_for_my_approval(tmp_path, decision):
    model = FakeModel(
        responses=[call("write_file", {"file_path": "/a.md", "content": "x"}), AIMessage("Done.")]
    )
    profile = replace(PROFILES["assistant"], approve=("write_file",))
    h = harness(tmp_path, model, profile=profile)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("write it"))
    while not reg._approvals:
        await asyncio.sleep(0.01)
    assert reg.session(s.id).status.root == "needs-me"
    [approval_id] = reg._approvals
    reg.decide(s.id, approval_id, decision)
    await reg.idle()

    [tool_message] = [m for m in model.seen[1] if isinstance(m, ToolMessage)]
    if decision == "approved":
        assert "Updated file /a.md" in tool_message.content
    else:
        assert "denied" in tool_message.content
    assert transcript(reg, s.id)[-1] == "Done."
    await h.aclose()


async def test_shared_links_are_parts_of_the_reply(tmp_path):
    model = FakeModel(
        responses=[
            call("share_link", {"url": "https://media.example/p/1", "title": "Rainy day", "kind": "jellyfin-playlist"}),
            AIMessage("Made your playlist."),
        ]
    )
    h = harness(tmp_path, model)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("playlist please"))
    await reg.idle()

    reply = reg.transcript(s.id)[-1].message
    assert [p.root.type for p in reply.parts] == ["text", "link"]
    assert str(reply.parts[1].root.url) == "https://media.example/p/1"
    assert reply.parts[1].root.kind == "jellyfin-playlist"
    await h.aclose()


async def test_halt_ends_the_turn_and_keeps_the_session_open(tmp_path):
    model = FakeModel(responses=[AIMessage("never")], gate=asyncio.Event())
    h = harness(tmp_path, model)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("think hard"))
    while not model.seen:
        await asyncio.sleep(0.01)
    await reg.halt(s.id)
    await reg.idle()

    assert reg.session(s.id).status.root == "idle"
    assert transcript(reg, s.id) == ["think hard"]
    await h.aclose()


async def test_mail_sent_mid_turn_comes_with_the_registrys_note(tmp_path):
    from bright_registry.registry import QUEUED

    gate = asyncio.Event()
    model = FakeModel(responses=[AIMessage("First."), AIMessage("Second.")], gate=gate)
    h = harness(tmp_path, model)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("one"))
    while not model.seen:
        await asyncio.sleep(0.01)
    reg.send(ME, s.id, text("two"))
    gate.set()
    await reg.idle()

    assert [m.content for m in model.seen[1] if m.type != "system"][-2:] == [QUEUED, "two"]
    await h.aclose()


async def test_mcp_servers_become_tools_and_get_the_trace(tmp_path):
    model = FakeModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {"name": "shout", "args": {"text": "hi"}, "id": "c1"},
                    {"name": "yell", "args": {"text": "yo"}, "id": "c2"},
                ],
            ),
            AIMessage("Shouted."),
        ]
    )
    servers = [
        McpServerStdio(
            name=name,
            command=sys.executable,
            args=[str(Path(__file__).parent / "mcp_server.py"), tool],
            env=[EnvVariable(name="PATH", value="/usr/bin")],
        )
        for name, tool in [("one", "shout"), ("two", "yell")]
    ]
    h = harness(tmp_path, model, mcp_servers=servers)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("shout hi"))
    await reg.idle()

    results = [m.content[0]["text"] for m in model.seen[1] if isinstance(m, ToolMessage)]
    assert [r.split()[0] for r in results] == ["HI", "YO"]
    assert all(r.split()[1].startswith("00-" + s.trace_id) for r in results)
    assert transcript(reg, s.id)[-1] == "Shouted."
    await h.aclose()


async def test_model_and_tool_spans_land_in_the_session_trace(tmp_path):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from bright_registry import tracing

    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(tracing.provider())
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    model = FakeModel(
        responses=[call("write_file", {"file_path": "/t.md", "content": "x"}), AIMessage("ok")]
    )
    h = harness(tmp_path, model)
    reg = registry(h)

    s = reg.create_session(ME, harness=NAME, task=text("go"))
    await reg.idle()

    spans = [sp for sp in exporter.get_finished_spans() if format(sp.context.trace_id, "032x") == s.trace_id]
    kinds = {sp.attributes.get("openinference.span.kind") for sp in spans}
    assert {"AGENT", "LLM", "TOOL"} <= kinds
    await h.aclose()


def test_gateway_chat_flattens_system_blocks():
    from langchain_core.messages import HumanMessage, SystemMessage

    model = GatewayChat(model="local", base_url="http://gateway.test/v1", api_key="k")
    payload = model._get_request_payload(
        [
            SystemMessage([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]),
            HumanMessage("hi"),
        ]
    )
    assert payload["messages"][0]["content"] == "a\n\nb"


async def test_tool_call_events_follow_each_call(tmp_path):
    model = FakeModel(
        responses=[call("write_file", {"file_path": "/n.md", "content": "x"}, id="w1"), AIMessage("ok")]
    )
    h = harness(tmp_path, model)
    reg = registry(h)
    events: list[ToolCallEvent] = []
    original = reg.bus.publish

    def publish(e):
        if isinstance(e, ToolCallEvent):
            events.append(e)
        original(e)

    reg.bus.publish = publish
    reg.create_session(ME, harness=NAME, task=text("go"))
    await reg.idle()

    assert [(e.tool_call_id, e.title, e.status) for e in events] == [
        ("w1", "write_file", "in-progress"),
        ("w1", "write_file", "completed"),
    ]
    await h.aclose()
