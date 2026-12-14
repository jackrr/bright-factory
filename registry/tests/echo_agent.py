import asyncio
import uuid
from typing import Any

from acp import InitializeResponse, NewSessionResponse, PromptResponse, run_agent
from acp.schema import AgentMessageChunk, TextContentBlock


class EchoAgent:
    def on_connect(self, conn: Any) -> None:
        self.conn = conn
        self.mcp: dict[str, Any] = {}

    async def initialize(self, protocol_version: int, **kwargs: Any) -> InitializeResponse:
        return InitializeResponse(protocol_version=protocol_version)

    async def new_session(self, cwd: str, mcp_servers=None, **kwargs: Any) -> NewSessionResponse:
        session_id = str(uuid.uuid4())
        self.mcp[session_id] = mcp_servers or []
        return NewSessionResponse(session_id=session_id)

    async def prompt(self, session_id: str, prompt: list, **kwargs: Any) -> PromptResponse:
        servers = ",".join(
            f"{s.name}:{s.headers[0].value[:7]}" for s in self.mcp[session_id]
        )
        texts = " / ".join(b.text for b in prompt)
        await self.conn.session_update(
            session_id,
            AgentMessageChunk(
                session_update="agent_message_chunk",
                content=TextContentBlock(type="text", text=f"[{servers}] {texts}"),
            ),
        )
        return PromptResponse(stop_reason="end_turn")


if __name__ == "__main__":
    asyncio.run(run_agent(EchoAgent()))
