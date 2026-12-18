import json
import logging
import os
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import acp.telemetry
from acp import PROTOCOL_VERSION, RequestPermissionResponse, spawn_agent_process
from acp.client.connection import ClientSideConnection
from acp.schema import (
    AcceptElicitationResponse,
    AgentMessageChunk,
    AllowedOutcome,
    CancelElicitationResponse,
    ClientCapabilities,
    CreateElicitationResponse,
    DeclineElicitationResponse,
    DeniedOutcome,
    ElicitationCapabilities,
    ElicitationFormCapabilities,
    ElicitationFormRequestMode,
    ElicitationFormSessionMode,
    ElicitationMode,
    EnvVariable,
    HttpHeader,
    HttpMcpServer,
    Implementation,
    McpServerStdio,
    PermissionOption,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
)
from bright_protocol import Message, Session, TextPart, ToolCallEvent
from opentelemetry import context, trace
from opentelemetry.trace import Span, StatusCode

from bright_registry import elicitation, tracing
from bright_registry.harness import Turn, message_text

log = logging.getLogger(__name__)

CODE_MODE_TOOL = "execute"

# The acp library's own span per JSON-RPC message is noise in the session's trace.
acp.telemetry.TRACER = None

CAPABILITIES = ClientCapabilities(
    elicitation=ElicitationCapabilities(form=ElicitationFormCapabilities())
)


class _Client:
    """The registry's side of one agent connection: collects the agent's reply."""

    def __init__(self) -> None:
        self.collecting = True
        self.chunks: list[str] = []
        self.on_chunk: Callable[[str], None] = lambda text: None
        self.on_tool_call: Callable[[ToolCallStart | ToolCallProgress], None] = lambda u: None
        self.request_approval: Callable[[str, str | None], Awaitable[bool]] = _deny
        self.ask: Callable[[str, list[str]], Awaitable[str | None]] = _unanswered

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        if not self.collecting:
            return
        match update:
            case AgentMessageChunk(content=TextContentBlock(text=text)):
                self.chunks.append(text)
                self.on_chunk(text)
            case ToolCallStart() | ToolCallProgress():
                self.on_tool_call(update)

    async def request_permission(
        self,
        session_id: str,
        tool_call: ToolCallUpdate,
        options: list[PermissionOption],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        approved = await self.request_approval(_action(tool_call), tool_call.tool_call_id)
        kinds = ("allow_once", "allow_always") if approved else ("reject_once", "reject_always")
        option = next((o for k in kinds for o in options if o.kind == k), None)
        outcome = (
            AllowedOutcome(option_id=option.option_id, outcome="selected")
            if option
            else DeniedOutcome(outcome="cancelled")
        )
        return RequestPermissionResponse(outcome=outcome)

    async def create_elicitation(
        self, message: str, mode: ElicitationMode, **kwargs: Any
    ) -> CreateElicitationResponse:
        if not isinstance(mode, ElicitationFormSessionMode | ElicitationFormRequestMode):
            return DeclineElicitationResponse(action="decline")
        schema = mode.requested_schema.model_dump(mode="json", by_alias=True, exclude_none=True)
        content = await elicitation.ask(message, schema, self.ask)
        if content is None:
            return CancelElicitationResponse(action="cancel")
        return AcceptElicitationResponse(action="accept", content=content)

    def take_reply(self) -> str:
        reply, self.chunks = "".join(self.chunks), []
        return reply


class _TraceFile:
    """Where stdio MCP servers read the span to file their next request under, as a
    traceparent: the open tool call, else the turn, else the session's root. Their
    TRACEPARENT is fixed when they start; this follows the agent's work."""

    ENV = "BRIGHT_TRACEPARENT_FILE"

    def __init__(self, root: str):
        self.root = root
        self.dir = tempfile.mkdtemp(prefix="bright-trace-")
        self.path = os.path.join(self.dir, "traceparent")
        self.point(root)

    def point(self, traceparent: str | None) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            f.write(traceparent or self.root)
        os.replace(tmp, self.path)

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


@dataclass
class _Agent:
    stack: AsyncExitStack
    conn: ClientSideConnection
    client: _Client
    acp_session_id: str
    trace_file: _TraceFile | None


@dataclass
class AcpHarness:
    """Runs one agent process per live session over ACP (stdio).

    Sessions survive restarts: the agent's ACP session id is stored and reloaded with
    session/load when the agent supports it; otherwise the transcript is replayed into
    the first prompt of a fresh ACP session.
    """

    command: str
    args: Sequence[str] = ()
    cwd: str = field(default_factory=os.getcwd)
    env: Mapping[str, str] = field(default_factory=dict)
    sessions_mcp_url: str | None = None
    mcp_servers: Sequence[HttpMcpServer | McpServerStdio] = ()
    instructions: str | None = None
    _agents: dict[str, _Agent] = field(default_factory=dict, init=False)

    async def run_turn(self, turn: Turn) -> None:
        agent = self._agents.get(turn.session.id)
        fresh = False
        replay: list[Message] = []
        if agent is None:
            agent, resumed = await self._start(turn)
            self._agents[turn.session.id] = agent
            if not resumed:
                fresh = True
                replay = turn.history()
        trace_file = agent.trace_file
        on_span = (lambda ctx: trace_file.point(tracing.traceparent(ctx))) if trace_file else None
        tool_spans = _ToolSpans(context.get_current(), on_span)
        try:
            agent.client.take_reply()
            agent.client.on_chunk = turn.emit_delta

            def on_tool_call(u: ToolCallStart | ToolCallProgress) -> None:
                tool_spans.update(u)
                turn.emit_tool_call(_tool_call_event(turn.session.id, u))

            agent.client.on_tool_call = on_tool_call
            agent.client.request_approval = turn.request_approval
            agent.client.ask = turn.ask
            await agent.conn.prompt(
                session_id=agent.acp_session_id,
                prompt=_blocks(self.instructions if fresh else None, replay, turn.prompt),
            )
        except BaseException:
            await self.close(turn.session.id)
            raise
        finally:
            agent.client.on_tool_call = lambda u: None
            agent.client.ask = _unanswered
            tool_spans.end_all()
            if trace_file:
                trace_file.point(None)
        if reply := agent.client.take_reply():
            turn.emit([TextPart(type="text", text=reply)])

    async def cancel(self, session_id: str) -> None:
        if agent := self._agents.get(session_id):
            await agent.conn.cancel(session_id=agent.acp_session_id)

    async def close(self, session_id: str) -> None:
        if agent := self._agents.pop(session_id, None):
            await agent.stack.aclose()

    async def aclose(self) -> None:
        for session_id in list(self._agents):
            await self.close(session_id)

    async def _start(self, turn: Turn) -> tuple[_Agent, bool]:
        stack = AsyncExitStack()
        client = _Client()
        trace_file = None
        if traceparent := _traceparent(turn.session):
            trace_file = _TraceFile(traceparent)
            stack.callback(trace_file.close)
        try:
            conn, _ = await stack.enter_async_context(
                spawn_agent_process(
                    client,
                    self.command,
                    *self.args,
                    env=_trace_env({**os.environ, **self.env}, turn.session),
                    cwd=self.cwd,
                    use_unstable_protocol=True,
                )
            )
            init = await conn.initialize(
                protocol_version=PROTOCOL_VERSION,
                client_capabilities=CAPABILITIES,
                client_info=Implementation(name="bright-registry", version="0.1.0"),
            )
            mcp_servers = self._mcp_servers(turn, trace_file)
            caps = init.agent_capabilities
            if turn.agent_session_id and caps and caps.load_session:
                client.collecting = False
                await conn.load_session(
                    cwd=self.cwd,
                    session_id=turn.agent_session_id,
                    mcp_servers=mcp_servers,
                )
                client.collecting = True
                return _Agent(stack, conn, client, turn.agent_session_id, trace_file), True
            new = await conn.new_session(cwd=self.cwd, mcp_servers=mcp_servers)
            turn.set_agent_session_id(new.session_id)
            return _Agent(stack, conn, client, new.session_id, trace_file), False
        except BaseException:
            await stack.aclose()
            raise

    def _mcp_servers(
        self, turn: Turn, trace_file: _TraceFile | None
    ) -> list[HttpMcpServer | McpServerStdio]:
        servers: list[HttpMcpServer | McpServerStdio] = list(self.mcp_servers)
        if trace_file:
            trace_env = [
                EnvVariable(name="TRACEPARENT", value=trace_file.root),
                EnvVariable(name=_TraceFile.ENV, value=trace_file.path),
            ]
            servers = [
                s.model_copy(update={"env": [*s.env, *trace_env]})
                if isinstance(s, McpServerStdio)
                else s
                for s in servers
            ]
        if self.sessions_mcp_url:
            token = turn.issue_token()
            servers.append(
                HttpMcpServer(
                    name="sessions",
                    url=self.sessions_mcp_url,
                    headers=[HttpHeader(name="Authorization", value=f"Bearer {token}")],
                )
            )
        return servers


class _ToolSpans:
    """An execute_tool span for each tool call the agent reports during a turn.
    on_span hears of the innermost one open, or the turn's, whenever that changes."""

    def __init__(
        self,
        parent: context.Context,
        on_span: Callable[[context.Context], None] | None = None,
    ):
        self.parent = parent
        self.open: dict[str, Span] = {}
        self.on_span = on_span or (lambda ctx: None)
        self.on_span(parent)

    def _moved(self) -> None:
        spans = list(self.open.values())
        self.on_span(trace.set_span_in_context(spans[-1], self.parent) if spans else self.parent)

    def update(self, u: ToolCallStart | ToolCallProgress) -> None:
        span = self.open.get(u.tool_call_id)
        if span is None:
            span = self.open[u.tool_call_id] = tracing.start(
                "execute_tool",
                self.parent,
                attributes={
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.call.id": u.tool_call_id,
                    "openinference.span.kind": "TOOL",
                },
            )
            self._moved()
        if name := _tool_name(u):
            span.update_name(f"execute_tool {name}")
            span.set_attribute("gen_ai.tool.name", name)
        if title := _title(u):
            span.set_attribute("bright.tool.title", title)
        if u.kind:
            span.set_attribute("bright.tool.kind", u.kind)
        if u.raw_input is not None:
            span.set_attribute("gen_ai.tool.call.arguments", _json(u.raw_input))
            span.set_attribute("input.value", _json(u.raw_input))
        if u.raw_output is not None:
            span.set_attribute("gen_ai.tool.call.result", _json(u.raw_output))
            span.set_attribute("output.value", _json(u.raw_output))
        if u.status in ("completed", "failed"):
            if u.status == "failed":
                span.set_status(StatusCode.ERROR)
            span.end()
            del self.open[u.tool_call_id]
            self._moved()

    def end_all(self) -> None:
        for span in self.open.values():
            span.end()
        self.open.clear()


def _tool_name(u: ToolCallStart | ToolCallProgress) -> str | None:
    """claude-agent-acp names the tool in _meta; other agents only give a title."""
    meta = (u.field_meta or {}).get("claudeCode") or {}
    return meta.get("toolName") or _title(u)


def _title(u: ToolCallStart | ToolCallProgress) -> str | None:
    """opencode's code mode titles every call "execute": show its script, then the
    tools the script called."""
    if u.title != CODE_MODE_TOOL:
        return u.title
    output = u.raw_output if isinstance(u.raw_output, dict) else {}
    if calls := (output.get("metadata") or {}).get("toolCalls"):
        return ", ".join(_code_mode_call(c) for c in calls)
    code = (u.raw_input or {}).get("code") if isinstance(u.raw_input, dict) else None
    lines = [line.strip() for line in (code or "").splitlines() if line.strip()]
    return _clip(lines[0]) if lines else u.title


def _code_mode_call(call: dict[str, Any]) -> str:
    title = call.get("tool", "?")
    if args := call.get("input"):
        title += " " + _clip(_json(args))
    return title + (" (failed)" if call.get("status") == "error" else "")


def _clip(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _json(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _traceparent(session: Session) -> str | None:
    return tracing.traceparent(tracing.session_root(session.trace_id))


def _trace_env(env: dict[str, str], session: Session) -> dict[str, str]:
    """Hands the session's trace to the agent process, so the model gateway files its
    spans under the session's root: TRACEPARENT for agents that read it, and the header
    itself for Claude Code's requests."""
    traceparent = _traceparent(session)
    if traceparent is None:
        return env
    headers = env.get("ANTHROPIC_CUSTOM_HEADERS")
    return {
        **env,
        "TRACEPARENT": traceparent,
        "ANTHROPIC_CUSTOM_HEADERS": "\n".join(
            h for h in (headers, f"traceparent: {traceparent}") if h
        ),
    }


async def _deny(action: str, tool_call_id: str | None) -> bool:
    return False


async def _unanswered(text: str, options: list[str]) -> None:
    return None


def _action(tool_call: ToolCallUpdate) -> str:
    return tool_call.title or tool_call.name or tool_call.kind or tool_call.tool_call_id


def _tool_call_event(session_id: str, u: ToolCallStart | ToolCallProgress) -> ToolCallEvent:
    fields = {
        "title": _title(u),
        "kind": u.kind,
        "status": u.status and u.status.replace("_", "-"),
        "paths": u.locations and [loc.path for loc in u.locations],
    }
    return ToolCallEvent(
        type="tool-call",
        session_id=session_id,
        tool_call_id=u.tool_call_id,
        **{k: v for k, v in fields.items() if v is not None},
    )


def _blocks(
    instructions: str | None, replay: list[Message], prompt: list[Message]
) -> list[TextContentBlock]:
    blocks = []
    if instructions:
        blocks.append(TextContentBlock(type="text", text=instructions))
    if replay:
        transcript = "\n\n".join(f"[{m.role.root}] {message_text(m)}" for m in replay)
        blocks.append(
            TextContentBlock(
                type="text",
                text=f"Transcript of this session so far:\n\n{transcript}",
            )
        )
    blocks += [TextContentBlock(type="text", text=message_text(m)) for m in prompt]
    return blocks
