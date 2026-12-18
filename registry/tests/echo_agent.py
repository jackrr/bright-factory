import asyncio
import os
import uuid
from typing import Any

from acp import InitializeResponse, NewSessionResponse, PromptResponse, run_agent
from acp.schema import (
    AgentMessageChunk,
    AllowedOutcome,
    PermissionOption,
    TextContentBlock,
    ToolCallLocation,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
)


class EchoAgent:
    def on_connect(self, conn: Any) -> None:
        self.conn = conn
        self.mcp: dict[str, Any] = {}
        self.cancelled = asyncio.Event()

    async def initialize(self, protocol_version: int, **kwargs: Any) -> InitializeResponse:
        return InitializeResponse(protocol_version=protocol_version)

    async def new_session(self, cwd: str, mcp_servers=None, **kwargs: Any) -> NewSessionResponse:
        session_id = str(uuid.uuid4())
        self.mcp[session_id] = mcp_servers or []
        return NewSessionResponse(session_id=session_id)

    async def prompt(self, session_id: str, prompt: list, **kwargs: Any) -> PromptResponse:
        servers = ",".join(
            f"{s.name}:{s.headers[0].value[:7] if s.headers else s.url}"
            if hasattr(s, "headers")
            else f"{s.name}:{s.command}"
            for s in self.mcp[session_id]
        )
        texts = " / ".join(b.text for b in prompt)
        if texts == "wait":
            await self.conn.session_update(
                session_id,
                AgentMessageChunk(
                    session_update="agent_message_chunk",
                    content=TextContentBlock(type="text", text="partial"),
                ),
            )
            await self.cancelled.wait()
            return PromptResponse(stop_reason="cancelled")
        if texts.startswith("may I "):
            r = await self.conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(tool_call_id="t1", title=texts.removeprefix("may I ")),
                options=[
                    PermissionOption(option_id="yes", name="Allow", kind="allow_once"),
                    PermissionOption(option_id="no", name="Reject", kind="reject_once"),
                ],
            )
            texts = r.outcome.option_id if isinstance(r.outcome, AllowedOutcome) else "cancelled"
        if texts.startswith("env "):
            texts = os.environ.get(texts.removeprefix("env "), "")
        if texts.startswith("mcp-env "):
            name = texts.removeprefix("mcp-env ")
            texts = " ".join(
                e.value for s in self.mcp[session_id] for e in getattr(s, "env", []) if e.name == name
            )
        if texts.startswith("read "):
            path = texts.removeprefix("read ")
            await self.conn.session_update(
                session_id,
                ToolCallStart(
                    session_update="tool_call",
                    tool_call_id="t2",
                    title=f"Read {path}",
                    kind="read",
                    status="in_progress",
                    locations=[ToolCallLocation(path=path)],
                ),
            )
            await self.conn.session_update(
                session_id,
                ToolCallProgress(
                    session_update="tool_call_update", tool_call_id="t2", status="completed"
                ),
            )
        await self.conn.session_update(
            session_id,
            AgentMessageChunk(
                session_update="agent_message_chunk",
                content=TextContentBlock(type="text", text=f"[{servers}] {texts}"),
            ),
        )
        return PromptResponse(stop_reason="end_turn")

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        self.cancelled.set()


if __name__ == "__main__":
    asyncio.run(run_agent(EchoAgent()))
