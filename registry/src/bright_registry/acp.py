import logging
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from acp import PROTOCOL_VERSION, RequestPermissionResponse, spawn_agent_process
from acp.client.connection import ClientSideConnection
from acp.schema import (
    AgentMessageChunk,
    AllowedOutcome,
    DeniedOutcome,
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
from bright_protocol import Message, TextPart, ToolCallEvent

from bright_registry.harness import Turn, message_text

log = logging.getLogger(__name__)


class _Client:
    """The registry's side of one agent connection: collects the agent's reply."""

    def __init__(self) -> None:
        self.collecting = True
        self.chunks: list[str] = []
        self.on_chunk: Callable[[str], None] = lambda text: None
        self.on_tool_call: Callable[[ToolCallStart | ToolCallProgress], None] = lambda u: None
        self.request_approval: Callable[[str, str | None], Awaitable[bool]] = _deny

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

    def take_reply(self) -> str:
        reply, self.chunks = "".join(self.chunks), []
        return reply


@dataclass
class _Agent:
    stack: AsyncExitStack
    conn: ClientSideConnection
    client: _Client
    acp_session_id: str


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
    mcp_servers: Sequence[McpServerStdio] = ()
    _agents: dict[str, _Agent] = field(default_factory=dict, init=False)

    async def run_turn(self, turn: Turn) -> None:
        agent = self._agents.get(turn.session.id)
        replay: list[Message] = []
        if agent is None:
            agent, resumed = await self._start(turn)
            self._agents[turn.session.id] = agent
            if not resumed:
                replay = turn.history()
        try:
            agent.client.take_reply()
            agent.client.on_chunk = turn.emit_delta
            agent.client.on_tool_call = lambda u: turn.emit_tool_call(
                _tool_call_event(turn.session.id, u)
            )
            agent.client.request_approval = turn.request_approval
            await agent.conn.prompt(
                session_id=agent.acp_session_id, prompt=_blocks(replay, turn.prompt)
            )
        except BaseException:
            await self.close(turn.session.id)
            raise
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
        try:
            conn, _ = await stack.enter_async_context(
                spawn_agent_process(
                    client,
                    self.command,
                    *self.args,
                    env={**os.environ, **self.env},
                    cwd=self.cwd,
                )
            )
            init = await conn.initialize(
                protocol_version=PROTOCOL_VERSION,
                client_info=Implementation(name="bright-registry", version="0.1.0"),
            )
            mcp_servers = self._mcp_servers(turn)
            caps = init.agent_capabilities
            if turn.agent_session_id and caps and caps.load_session:
                client.collecting = False
                await conn.load_session(
                    cwd=self.cwd,
                    session_id=turn.agent_session_id,
                    mcp_servers=mcp_servers,
                )
                client.collecting = True
                return _Agent(stack, conn, client, turn.agent_session_id), True
            new = await conn.new_session(cwd=self.cwd, mcp_servers=mcp_servers)
            turn.set_agent_session_id(new.session_id)
            return _Agent(stack, conn, client, new.session_id), False
        except BaseException:
            await stack.aclose()
            raise

    def _mcp_servers(self, turn: Turn) -> list[HttpMcpServer | McpServerStdio]:
        servers: list[HttpMcpServer | McpServerStdio] = list(self.mcp_servers)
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


async def _deny(action: str, tool_call_id: str | None) -> bool:
    return False


def _action(tool_call: ToolCallUpdate) -> str:
    return tool_call.title or tool_call.name or tool_call.kind or tool_call.tool_call_id


def _tool_call_event(session_id: str, u: ToolCallStart | ToolCallProgress) -> ToolCallEvent:
    fields = {
        "title": u.title,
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


def _blocks(replay: list[Message], prompt: list[Message]) -> list[TextContentBlock]:
    blocks = []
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
