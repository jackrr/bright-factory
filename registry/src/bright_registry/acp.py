import asyncio
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import acp.telemetry
from acp import PROTOCOL_VERSION, RequestError, RequestPermissionResponse, spawn_agent_process
from acp.client.connection import ClientSideConnection
from acp.schema import (
    AcceptElicitationResponse,
    AgentMessageChunk,
    AllowedOutcome,
    CancelElicitationResponse,
    ClientCapabilities,
    ContentToolCallContent,
    CreateElicitationResponse,
    DeclineElicitationResponse,
    DeniedOutcome,
    ElicitationCapabilities,
    ElicitationFormCapabilities,
    ElicitationFormRequestMode,
    ElicitationFormSessionMode,
    ElicitationMode,
    Implementation,
    PermissionOption,
    PromptResponse,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
)
from bright_protocol import Message, Session, TextPart, ToolCallEvent
from opentelemetry import context, trace
from opentelemetry.trace import Span, StatusCode

from bright_registry import elicitation, tracing
from bright_registry.harness import Turn, TurnCutOff, message_text
from bright_registry.egress import Egress
from bright_registry.sandbox import PLACEHOLDER, McpServer, Sandbox, agent_env, client_env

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


@dataclass
class _Agent:
    stack: AsyncExitStack
    conn: ClientSideConnection
    client: _Client
    acp_session_id: str
    egress: Egress
    root: str | None
    """The session's latest turn's root span, as a traceparent; None without tracing."""

    def point(self, traceparent: str | None) -> None:
        """Files the agent's MCP requests under this span from now on, else the root."""
        self.egress.traceparent = traceparent or self.root


@dataclass
class AcpHarness:
    """Runs one agent process per live session over ACP (stdio), in the session's
    sandbox.

    Sessions survive restarts: the agent's ACP session id is stored and reloaded with
    session/load when the agent supports it; otherwise the transcript is replayed into
    the first prompt of a fresh ACP session.
    """

    command: str
    sandbox: Sandbox
    args: Sequence[str] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    sessions_mcp_url: str | None = None
    mcp_servers: Sequence[McpServer] = ()
    instructions: str | None = None
    _agents: dict[str, _Agent] = field(default_factory=dict, init=False)
    _unprompted: dict[str, bool] = field(default_factory=dict, init=False)
    """Sessions whose turn has not yet prompted the agent, and whether it was halted meanwhile."""
    _cancelling: set[str] = field(default_factory=set, init=False)
    """Sessions whose turn the user asked to stop. A "cancelled" stop reason from one
    of them is expected; from any other the turn was cut off."""

    async def run_turn(self, turn: Turn) -> None:
        self._unprompted[turn.session.id] = False
        self._cancelling.discard(turn.session.id)
        agent = self._agents.get(turn.session.id)
        if agent is not None:
            # Each turn is its own trace: point the agent's egress at this turn's root.
            agent.root = _traceparent(turn.session)
            agent.point(None)
        fresh = False
        replay: list[Message] = []
        if agent is None:
            try:
                agent, resumed = await self._start(turn)
            except BaseException:
                del self._unprompted[turn.session.id]
                raise
            self._agents[turn.session.id] = agent
            if not resumed:
                fresh = True
                replay = turn.history()
        on_span = (lambda ctx: agent.point(tracing.traceparent(ctx))) if agent.root else None
        tool_spans = _ToolSpans(context.get_current(), on_span)
        result: PromptResponse | None = None
        try:
            agent.client.take_reply()
            agent.client.on_chunk = turn.emit_delta

            def on_tool_call(u: ToolCallStart | ToolCallProgress) -> None:
                known = tool_spans.update(u)
                turn.emit_tool_call(_tool_call_event(turn.session.id, u, known))

            agent.client.on_tool_call = on_tool_call
            agent.client.request_approval = turn.request_approval
            agent.client.ask = turn.ask
            prompt = asyncio.create_task(
                agent.conn.prompt(
                    session_id=agent.acp_session_id,
                    prompt=_blocks(
                        self.instructions if fresh else None, replay, turn.prompt, turn.note
                    ),
                )
            )
            if self._unprompted.pop(turn.session.id):
                await asyncio.sleep(0)  # the prompt goes out before the cancel
                await agent.conn.cancel(session_id=agent.acp_session_id)
            result = await prompt
        except ConnectionError as e:
            # The agent's connection went away mid-turn — e.g. a rebuild killed its
            # process — so the turn ended with no reply. Drop the dead agent so a
            # re-run starts a fresh one, and unless the user stopped the turn, raise
            # so the mail is kept and the turn is re-run rather than dropped.
            await self._stop(turn.session.id)
            if turn.session.id not in self._cancelling:
                raise TurnCutOff(turn.session.id, "the agent connection went away") from e
            return
        except BaseException:
            await self._stop(turn.session.id)
            raise
        finally:
            agent.client.on_tool_call = lambda u: None
            agent.client.ask = _unanswered
            tool_spans.end_all()
            agent.point(None)
        if turn.session.id not in self._cancelling and (
            result is None or result.stop_reason == "cancelled"
        ):
            # The agent ended the turn without the user asking it to — it was told to
            # stop, or exited first — so there is no reply. Raise so the mail is kept
            # and the turn is re-run instead of an empty reply passing for a finished
            # one, which is what silently dropped these turns.
            raise TurnCutOff(
                turn.session.id,
                "the agent stopped with no reply"
                if result is None
                else f"the agent stopped with {result.stop_reason!r}",
            )
        if reply := agent.client.take_reply():
            turn.emit([TextPart(type="text", text=reply)])

    async def cancel(self, session_id: str) -> None:
        # Remember the user asked for this turn to stop, so a "cancelled" stop reason
        # (or a connection that goes away with it) is not mistaken for a cut-off.
        self._cancelling.add(session_id)
        if session_id in self._unprompted:
            self._unprompted[session_id] = True
        elif agent := self._agents.get(session_id):
            await agent.conn.cancel(session_id=agent.acp_session_id)

    async def close(self, session_id: str) -> None:
        """The session is over: stops its agent and removes its sandbox."""
        self._cancelling.discard(session_id)
        await self._stop(session_id)
        await self.sandbox.remove(session_id)

    async def aclose(self) -> None:
        """Stops every agent; sandboxes stay for their sessions to resume in."""
        for session_id in list(self._agents):
            await self._stop(session_id)

    async def _stop(self, session_id: str) -> None:
        if agent := self._agents.pop(session_id, None):
            await agent.stack.aclose()

    async def _start(self, turn: Turn) -> tuple[_Agent, bool]:
        """Readies the session's sandbox and its egress proxy, and starts the agent in
        it. The agent gets only the harness's env: the session's own variables, e.g.
        GH_TOKEN, are placeholders whose real values the proxy's credentials can name."""
        stack = AsyncExitStack()
        client = _Client()
        session_id = turn.session.id
        try:
            session_env = await turn.env()
            egress, mcp_servers = await self.sandbox.start(
                session_id, self._mcp_servers(turn), {**os.environ, **session_env}
            )
            stack.push_async_callback(egress.close)
            root = _traceparent(turn.session)
            egress.traceparent = root
            env = _trace_env(
                {**self.env, **{k: PLACEHOLDER for k in session_env}, **agent_env()}, turn.session
            )
            command, *args = self.sandbox.command(session_id, self.command, self.args, env)
            conn, _ = await stack.enter_async_context(
                spawn_agent_process(
                    client,
                    command,
                    *args,
                    env=client_env(),
                    cwd=os.getcwd(),
                    use_unstable_protocol=True,
                )
            )
            init = await conn.initialize(
                protocol_version=PROTOCOL_VERSION,
                client_capabilities=CAPABILITIES,
                client_info=Implementation(name="bright-registry", version="0.1.0"),
            )
            caps = init.agent_capabilities
            cwd = self.sandbox.spec.cwd
            if turn.agent_session_id and caps and caps.load_session:
                client.collecting = False
                try:
                    await conn.load_session(
                        cwd=cwd,
                        session_id=turn.agent_session_id,
                        mcp_servers=mcp_servers,
                    )
                    return _Agent(stack, conn, client, turn.agent_session_id, egress, root), True
                except RequestError as e:
                    # e.g. its sandbox was removed, and the agent's session with it
                    log.warning("session %s: cannot load its agent session: %s", session_id, e)
                finally:
                    client.collecting = True
            new = await conn.new_session(cwd=cwd, mcp_servers=mcp_servers)
            turn.set_agent_session_id(new.session_id)
            return _Agent(stack, conn, client, new.session_id, egress, root), False
        except BaseException:
            await stack.aclose()
            raise

    def _mcp_servers(self, turn: Turn) -> list[McpServer]:
        servers = list(self.mcp_servers)
        if self.sessions_mcp_url:
            token = turn.issue_token()
            servers.append(
                McpServer(
                    name="sessions",
                    url=self.sessions_mcp_url,
                    headers={"Authorization": f"Bearer {token}"},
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
        self.calls: dict[str, ToolCallStart | ToolCallProgress] = {}
        self.on_span = on_span or (lambda ctx: None)
        self.on_span(parent)

    def _moved(self) -> None:
        spans = list(self.open.values())
        self.on_span(trace.set_span_in_context(spans[-1], self.parent) if spans else self.parent)

    def update(self, u: ToolCallStart | ToolCallProgress) -> ToolCallStart | ToolCallProgress:
        """Returns the call as known so far: an update carries only what changed."""
        if known := self.calls.get(u.tool_call_id):
            u = known.model_copy(
                update={k: v for k in u.model_fields_set if (v := getattr(u, k)) is not None}
            )
        self.calls[u.tool_call_id] = u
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
        if text := _content_text(u):
            span.set_attribute("output.value", text)
            span.set_attribute("output.mime_type", "text/plain")
        if u.status in ("completed", "failed"):
            if u.status == "failed":
                span.set_status(StatusCode.ERROR)
            span.end()
            del self.open[u.tool_call_id]
            self._moved()
        return u

    def end_all(self) -> None:
        for span in self.open.values():
            span.end()
        self.open.clear()


def _tool_name(u: ToolCallStart | ToolCallProgress) -> str | None:
    """claude-agent-acp names the tool in _meta. opencode titles some calls with the
    tool's name (question, execute) and others with what they do, e.g. a shell command."""
    meta = (u.field_meta or {}).get("claudeCode") or {}
    if name := meta.get("toolName"):
        return name
    if u.title and _TOOL_NAME.fullmatch(u.title):
        return u.title
    if u.kind == "execute":
        return "shell"
    return u.kind


_TOOL_NAME = re.compile(r"[\w.-]+")


def _content_text(u: ToolCallStart | ToolCallProgress) -> str:
    """What the tool call showed, e.g. a shell command's output, which opencode puts
    in content rather than raw_output."""
    return "\n".join(
        c.content.text
        for c in u.content or []
        if isinstance(c, ContentToolCallContent) and isinstance(c.content, TextContentBlock)
    )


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
    """Hands the session's latest turn's trace to the agent process, so the model
    gateway files its spans under the turn's root: TRACEPARENT for agents that read
    it, and the header itself for Claude Code's requests."""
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


def _tool_call_event(
    session_id: str,
    u: ToolCallStart | ToolCallProgress,
    known: ToolCallStart | ToolCallProgress,
) -> ToolCallEvent:
    """What changed in this update; its title from all that is known of the call."""
    retitled = {"title", "raw_input", "raw_output"} & u.model_fields_set
    fields = {
        "title": _title(known) if retitled else None,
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
    instructions: str | None,
    replay: list[Message],
    prompt: list[Message],
    note: str | None = None,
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
    if note:
        blocks.append(TextContentBlock(type="text", text=note))
    blocks += [TextContentBlock(type="text", text=message_text(m)) for m in prompt]
    return blocks
