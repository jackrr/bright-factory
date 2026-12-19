"""The issue's first acceptance flow, with fake models: the assistant spawns a coding
child through the real sessions MCP endpoint, relays its question to me, and passes my
answer back."""

import asyncio
import re
import socket
from contextlib import asynccontextmanager

import pytest
import uvicorn
from langchain_core.messages import AIMessage
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from test_deepagents_harness import NAME, FakeModel, harness, text, transcript

from bright_registry import tracing
from bright_registry.main import create_app
from bright_registry.registry import ME, Registry
from bright_registry.store import Store

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Coder:
    """A child that asks its parent one question, then finishes with the answer."""

    def __init__(self):
        self.registry: Registry | None = None
        self.prompts: list[str] = []

    async def run_turn(self, turn):
        from bright_registry.harness import message_text

        self.prompts += [message_text(m) for m in turn.prompt]
        if len(self.prompts) == 1:
            self.registry.ask_parent(turn.session.id, "Which pages get dark mode?")
        else:
            turn.emit(text("Dark mode added."))

    async def cancel(self, session_id): ...
    async def close(self, session_id): ...
    async def aclose(self): ...


def call(name: str, args: dict) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"{name}-1"}])


def child_question(messages) -> str:
    for m in reversed(messages):
        if found := re.search(r"Question (\S+) from child session", str(m.content)):
            return found.group(1)
    raise AssertionError("no child question in the conversation")


@asynccontextmanager
async def serve(app, sock):
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield
    finally:
        server.should_exit = True
        await task


async def test_assistant_relays_a_childs_question_to_me_and_back(tmp_path):
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(tracing.provider())
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))

    model = FakeModel(
        responses=[
            call("spawn_session", {"task": "Add dark mode", "harness": "coder", "app": "blog"}),
            AIMessage("On it."),
            call("ask_parent", {"question": "The coder asks: which pages get dark mode?"}),
            AIMessage("Asked you."),
            lambda messages: call(
                "answer_child", {"question_id": child_question(messages), "answer": "All of them."}
            ),
            AIMessage("Passed it on."),
        ]
    )
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
    assistant = harness(tmp_path, model, sessions_mcp_url=url)
    coder = Coder()
    reg = Registry(Store(), {NAME: assistant, "coder": coder})
    coder.registry = reg

    async with serve(create_app(reg), sock):
        top = reg.create_session(ME, harness=NAME, task=text("Add dark mode to my blog"))
        while not reg.store.open_questions_from(top.id):
            await asyncio.sleep(0.05)
        await reg.idle()

        assert reg.session(top.id).status.root == "needs-me"
        [child] = reg.children(top.id)
        assert child.status.root == "waiting-on-parent"
        assert child.sandbox == "blog"

        [question] = reg.store.open_questions_from(top.id)
        reg.answer(ME, question.id, "All of them.")
        while len(coder.prompts) < 2:
            await asyncio.sleep(0.05)
        await reg.idle()

    assert coder.prompts[1].endswith(": All of them.")
    assert transcript(reg, child.id)[-1] == "Dark mode added."
    assert transcript(reg, top.id)[-1] == "Passed it on."

    child_root = next(
        s for s in exporter.get_finished_spans()
        if s.name.startswith("create_agent") and format(s.context.trace_id, "032x") == child.trace_id
    )
    [link] = child_root.links
    assert format(link.context.trace_id, "032x") == top.trace_id
