import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable, Collection, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

import aiosqlite
from acp.schema import HttpMcpServer, McpServerStdio
from bright_protocol import LinkPart, Message, Part, TextPart, ToolCallEvent
from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend, StateBackend
from fastmcp.client.transports import ClientTransport, StdioTransport, StreamableHttpTransport
from langchain_core._api import suppress_langchain_beta_warning
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command, Interrupt
from opentelemetry import context

from bright_registry import tracing
from bright_registry.harness import Turn, message_text

with suppress_langchain_beta_warning():
    from langchain.mcp import MCPAdapter


@dataclass(frozen=True)
class Profile:
    prompt: str
    backend: str
    """scratch: files live in the conversation's checkpoint. shell: files and execute
    work in the harness's cwd."""
    approve: tuple[str, ...] = ()
    """Tools that wait for my approval before they run."""


def _prompt(name: str) -> str:
    return files("bright_assistant").joinpath(f"prompts/{name}.md").read_text()


PROFILES = {
    "assistant": Profile(_prompt("assistant"), "scratch"),
    "coder": Profile(_prompt("coder"), "shell", ("execute",)),
}


@dataclass(frozen=True)
class Gateway:
    url: str
    api_key: str | None = None
    max_tokens: int = 8192


class GatewayChat(ChatOpenAI):
    """Deep Agents sends the system prompt as content blocks, which OpenAI-compatible
    proxies may drop; this flattens them to one string."""

    def _get_request_payload(self, input_: Any, *, stop: list[str] | None = None, **kwargs: Any) -> dict:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        for m in payload.get("messages", []):
            if m.get("role") in ("system", "developer") and isinstance(m.get("content"), list):
                m["content"] = "\n\n".join(
                    b.get("text", "") for b in m["content"] if isinstance(b, dict)
                )
        return payload


class Checkpoints:
    """One SQLite checkpointer, shared by every Deep Agents harness entry."""

    def __init__(self, path: Path):
        self.path = path
        self._saver: AsyncSqliteSaver | None = None

    async def saver(self) -> AsyncSqliteSaver:
        if self._saver is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._saver = AsyncSqliteSaver(await aiosqlite.connect(self.path))
            await self._saver.setup()
        return self._saver

    async def aclose(self) -> None:
        if self._saver is not None:
            saver, self._saver = self._saver, None
            await saver.conn.close()


_instrumented = False


def _instrument() -> None:
    global _instrumented
    if not _instrumented:
        from openinference.instrumentation.langchain import LangChainInstrumentor

        LangChainInstrumentor().instrument()
        _instrumented = True


@dataclass
class DeepAgentHarness:
    """Runs a Deep Agents graph in the registry's process. Nothing stays resident
    between turns: each turn rebuilds the graph and resumes the session's thread from
    the checkpoint."""

    name: str
    profile: Profile
    model: str
    gateway: Gateway | None
    checkpoints: Checkpoints
    cwd: str = field(default_factory=os.getcwd)
    sessions_mcp_url: str | None = None
    mcp_servers: Sequence[HttpMcpServer | McpServerStdio] = ()
    instructions: str | None = None
    withheld_env: Collection[str] = ()
    """Variables of the registry's environment kept from the coder's shell."""
    harnesses: Sequence[str] = ()
    chat_model: Callable[[str | None], BaseChatModel] | None = None
    _running: dict[str, asyncio.Task] = field(default_factory=dict, init=False)

    async def run_turn(self, turn: Turn) -> None:
        _instrument()
        reply = _Reply(turn)
        task = asyncio.create_task(self._run(turn, reply))
        self._running[turn.session.id] = task
        try:
            await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
        finally:
            del self._running[turn.session.id]
        reply.flush()

    async def cancel(self, session_id: str) -> None:
        if task := self._running.get(session_id):
            task.cancel()

    async def close(self, session_id: str) -> None:
        pass

    async def aclose(self) -> None:
        await self.checkpoints.aclose()

    async def _run(self, turn: Turn, reply: "_Reply") -> None:
        traceparent = tracing.traceparent(context.get_current())
        async with self._mcp_tools(turn, traceparent) as tools:
            agent = create_deep_agent(
                model=self._model(traceparent),
                tools=[*tools, _share_link(reply)],
                system_prompt=self._system_prompt(),
                backend=self._backend(),
                interrupt_on={
                    t: {"allowed_decisions": ["approve", "reject"]} for t in self.profile.approve
                }
                or None,
                checkpointer=await self.checkpoints.saver(),
                name=self.name,
            )
            config = {"configurable": {"thread_id": turn.session.id}}
            state = await agent.aget_state(config)
            seed = [] if state.values.get("messages") else _messages(turn.history())
            note = [HumanMessage(turn.note)] if turn.note else []
            graph_input: Any = {"messages": [*seed, *note, *_messages(turn.prompt)]}
            while interrupts := await self._stream(agent, graph_input, config, turn, reply):
                graph_input = Command(resume=await _decide(interrupts, turn))

    async def _stream(
        self, agent: Any, graph_input: Any, config: dict, turn: Turn, reply: "_Reply"
    ) -> list[Interrupt]:
        interrupts: list[Interrupt] = []
        async for mode, chunk in agent.astream(
            graph_input, config, stream_mode=["messages", "updates"]
        ):
            if mode == "messages":
                message, meta = chunk
                if isinstance(message, AIMessage) and meta.get("lc_agent_name") == self.name:
                    reply.delta(message.id, _text(message.content))
                continue
            for node, update in chunk.items():
                if node == "__interrupt__":
                    interrupts.extend(update)
                    continue
                messages = update.get("messages") if isinstance(update, dict) else None
                for m in messages if isinstance(messages, list) else ():
                    for event in _tool_events(turn.session.id, m):
                        turn.emit_tool_call(event)
        return interrupts

    def _model(self, traceparent: str | None) -> BaseChatModel:
        if self.chat_model:
            return self.chat_model(traceparent)
        if self.gateway is None:
            raise RuntimeError(f"harness {self.name} needs a [gateway] to reach its model")
        return GatewayChat(
            model=self.model,
            base_url=self.gateway.url,
            api_key=self.gateway.api_key or "unused",
            max_tokens=self.gateway.max_tokens,
            use_responses_api=False,
            streaming=True,
            default_headers={"traceparent": traceparent} if traceparent else None,
        )

    def _system_prompt(self) -> str:
        parts = [self.profile.prompt]
        if self.harnesses:
            parts.append(
                "Harnesses you can name in spawn_session: " + ", ".join(self.harnesses) + "."
            )
        if self.instructions:
            parts.append(self.instructions)
        return "\n\n".join(parts)

    def _backend(self) -> Any:
        if self.profile.backend == "shell":
            env = {k: v for k, v in os.environ.items() if k not in self.withheld_env}
            return LocalShellBackend(root_dir=self.cwd, env=env)
        return StateBackend()

    @asynccontextmanager
    async def _mcp_tools(self, turn: Turn, traceparent: str | None) -> AsyncIterator[list[BaseTool]]:
        transports: list[ClientTransport] = []
        for s in self.mcp_servers:
            if isinstance(s, McpServerStdio):
                env = {e.name: e.value for e in s.env}
                if traceparent:
                    env["TRACEPARENT"] = traceparent
                transports.append(StdioTransport(s.command, list(s.args), env=env))
            else:
                headers = {h.name: h.value for h in s.headers}
                transports.append(StreamableHttpTransport(s.url, headers=headers))
        if self.sessions_mcp_url:
            headers = {"Authorization": f"Bearer {turn.issue_token()}"}
            transports.append(StreamableHttpTransport(self.sessions_mcp_url, headers=headers))
        async with AsyncExitStack() as stack:
            tools: list[BaseTool] = []
            for t in transports:
                adapter = await stack.enter_async_context(MCPAdapter(t))
                tools += await adapter.list_tools()
            yield tools


class _Reply:
    """The agent's reply this turn: its text, streamed as it comes, and the links it
    shares, sent together as one message at the end."""

    def __init__(self, turn: Turn):
        self.turn = turn
        self.text: list[str] = []
        self.links: list[Part] = []
        self._message_id: str | None = None

    def delta(self, message_id: str | None, text: str) -> None:
        if not text:
            return
        if message_id != self._message_id and self.text:
            text = "\n\n" + text
        self._message_id = message_id
        self.text.append(text)
        self.turn.emit_delta(text)

    def flush(self) -> None:
        parts: list[Part] = []
        if text := "".join(self.text).strip():
            parts.append(TextPart(type="text", text=text))
        parts += self.links
        if parts:
            self.turn.emit(parts)


def _share_link(reply: _Reply) -> BaseTool:
    @tool
    def share_link(url: str, title: str | None = None, kind: str | None = None) -> str:
        """Attach a link to your reply, for something the user should open, such as
        a playlist you made. kind says what it points at, e.g. jellyfin-playlist."""
        reply.links.append(LinkPart(type="link", url=url, title=title, kind=kind))
        return "Attached to your reply."

    return share_link


async def _decide(interrupts: list[Interrupt], turn: Turn) -> Any:
    """Asks me about each tool call the agent paused on, and resumes with my decisions."""
    resumes = {}
    for it in interrupts:
        requests = it.value.get("action_requests") if isinstance(it.value, dict) else None
        if requests is None:
            raise RuntimeError(f"agent paused on an unsupported interrupt: {it.value!r}")
        decisions = []
        for r in requests:
            approved = await turn.request_approval(f"{r['name']}: {_json(r['args'])}", None)
            decisions.append(
                {"type": "approve"}
                if approved
                else {"type": "reject", "message": "The user denied this tool call."}
            )
        resumes[it.id] = {"decisions": decisions}
    return next(iter(resumes.values())) if len(resumes) == 1 else resumes


def _messages(messages: list[Message]) -> list[BaseMessage]:
    return [
        AIMessage(message_text(m)) if m.role.root == "agent" else HumanMessage(message_text(m))
        for m in messages
    ]


def _tool_events(session_id: str, m: BaseMessage) -> list[ToolCallEvent]:
    if isinstance(m, AIMessage):
        return [
            ToolCallEvent(
                type="tool-call",
                session_id=session_id,
                tool_call_id=c["id"],
                title=c["name"],
                status="in-progress",
            )
            for c in m.tool_calls
            if c.get("id")
        ]
    if isinstance(m, ToolMessage):
        return [
            ToolCallEvent(
                type="tool-call",
                session_id=session_id,
                tool_call_id=m.tool_call_id,
                title=m.name,
                status="failed" if m.status == "error" else "completed",
            )
        ]
    return []


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(
        b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
    )


def _json(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)
