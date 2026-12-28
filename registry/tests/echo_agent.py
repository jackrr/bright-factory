import asyncio
import json
import os
import uuid
from typing import Any

from acp import InitializeResponse, NewSessionResponse, PromptResponse, run_agent
from acp.schema import (
    AgentMessageChunk,
    AllowedOutcome,
    ContentToolCallContent,
    ElicitationFormSessionMode,
    ElicitationSchema,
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
        self.cut_off: set[str] = set()

    async def initialize(
        self, protocol_version: int, client_capabilities=None, **kwargs: Any
    ) -> InitializeResponse:
        self.can_elicit = bool(
            client_capabilities
            and client_capabilities.elicitation
            and client_capabilities.elicitation.form is not None
        )
        return InitializeResponse(protocol_version=protocol_version)

    async def new_session(self, cwd: str, mcp_servers=None, **kwargs: Any) -> NewSessionResponse:
        session_id = str(uuid.uuid4())
        self.mcp[session_id] = mcp_servers or []
        return NewSessionResponse(session_id=session_id)

    async def prompt(self, session_id: str, prompt: list, **kwargs: Any) -> PromptResponse:
        servers = ",".join(f"{s.name}:{s.url}" for s in self.mcp[session_id])
        texts = " / ".join(b.text for b in prompt)
        if texts == "sleep":
            await asyncio.sleep(0.3)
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
        if texts == "cut off":
            # A turn the agent ends with no reply and no cancel from the user, as a
            # rebuild killing its process mid-turn does. The first one just ends; a
            # re-run gets through, so a test can tell a re-run from a dropped turn.
            if session_id not in self.cut_off:
                self.cut_off.add(session_id)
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
        if texts.startswith("pick ") and self.can_elicit:
            options = texts.removeprefix("pick ").split(",")
            r = await self.conn.create_elicitation(
                message="Which film?",
                mode=ElicitationFormSessionMode(
                    session_id=session_id,
                    requested_schema=ElicitationSchema(
                        properties={
                            "film": {
                                "type": "string",
                                "title": "Which film should I add?",
                                "oneOf": [{"const": f"id-{o}", "title": o} for o in options],
                            },
                            "film_custom": {"type": "string", "title": "Which film (other)"},
                        },
                    ),
                ),
            )
            texts = json.dumps({"action": r.action, "content": getattr(r, "content", None)})
        if texts.startswith("mcp-call "):
            route = "mcp-" + texts.removeprefix("mcp-call ")
            update = dict(session_update="tool_call_update", tool_call_id="t3")
            await self.conn.session_update(
                session_id, ToolCallStart(session_update="tool_call", tool_call_id="t3", title="Lookup")
            )
            await asyncio.sleep(0.2)
            during = await through_proxy(route)
            await self.conn.session_update(session_id, ToolCallProgress(**update, status="completed"))
            await asyncio.sleep(0.2)
            texts = f"{during} {await through_proxy(route)}"
        if texts.startswith("env "):
            texts = os.environ.get(texts.removeprefix("env "), "")
        if texts == "code mode":
            code = "return await movies.search({query: 'Werwulf'})"
            update = dict(session_update="tool_call_update", tool_call_id="t4")
            await self.conn.session_update(
                session_id,
                ToolCallStart(
                    session_update="tool_call",
                    tool_call_id="t4",
                    title="execute",
                    kind="other",
                    status="pending",
                    raw_input={"code": code},
                ),
            )
            await self.conn.session_update(
                session_id,
                ToolCallProgress(
                    **update,
                    status="completed",
                    raw_output={
                        "output": "[]",
                        "metadata": {
                            "toolCalls": [
                                {"tool": "movies.search", "status": "completed", "input": {"query": "Werwulf"}},
                                {"tool": "movies.add", "status": "error"},
                            ]
                        },
                    },
                ),
            )
        if texts.startswith("run "):
            await self.conn.session_update(
                session_id,
                ToolCallStart(
                    session_update="tool_call",
                    tool_call_id="t5",
                    title=texts.removeprefix("run "),
                    kind="execute",
                    status="in_progress",
                ),
            )
            await self.conn.session_update(
                session_id,
                ToolCallProgress(
                    session_update="tool_call_update",
                    tool_call_id="t5",
                    status="completed",
                    content=[ContentToolCallContent(type="content", content=TextContentBlock(type="text", text="hosts"))],
                    raw_output={"metadata": {"exit": 0}},
                ),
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


async def through_proxy(route: str) -> str:
    """POSTs to an upstream of the session's proxy, with a traceparent of its own, and
    returns the response body."""
    reader, writer = await asyncio.open_unix_connection(os.environ["FAKE_EGRESS"])
    writer.write(
        f"POST /{route} HTTP/1.1\r\nHost: 127.0.0.1:3128\r\n"
        "traceparent: forged\r\nContent-Length: 0\r\n\r\n".encode()
    )
    response = await reader.read()
    writer.close()
    return response.split(b"\r\n\r\n", 1)[1].decode()


if __name__ == "__main__":
    asyncio.run(run_agent(EchoAgent(), use_unstable_protocol=True))
