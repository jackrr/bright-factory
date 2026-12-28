from collections.abc import Callable, Iterator
from contextlib import contextmanager

from bright_protocol import Answered, Asked, Message, Sent, Session, TextPart
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from opentelemetry import context
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from bright_registry.loops import ListedLoop, Loop, Loops, validate
from bright_registry.registry import Forbidden, NotFound, Registry, RegistryError

PATH = "/mcp"

END_TURN = "end your turn: the answer arrives as your next message."

INSTRUCTIONS = (
    "Orchestrate other agents. Spawn child sessions for work you want done, message them, "
    "and answer their questions. When you need your parent to decide something, call "
    f"ask_parent and {END_TURN} Report results to your parent with send_to_parent. Children's "
    "messages, questions and status changes arrive as messages too."
)


def create(
    registry: Callable[[], Registry], loops: Callable[[], Loops]
) -> tuple[MCPServer, ASGIApp]:
    """The sessions MCP server and its ASGI endpoint. Every call is made as the session
    whose token it carries; run the server's session manager for the endpoint to work."""
    server = MCPServer("sessions", instructions=INSTRUCTIONS)

    @server.tool()
    async def spawn_session(
        task: str, ctx: Context, harness: str | None = None, app: str | None = None
    ) -> Session:
        """Start a child session working on task. harness picks the agent (defaults to
        your own); app names the sandbox to run it in."""
        with _tool_errors():
            caller = _caller(ctx)
            reg = registry()
            return reg.create_session(
                caller,
                harness=harness or reg.session(caller).harness,
                sandbox=app,
                task=[TextPart(type="text", text=task)],
            )

    @server.tool()
    async def send_to_session(child_id: str, message: str, ctx: Context) -> Sent:
        """Message one of your own children."""
        with _tool_errors():
            reg = registry()
            queued = reg.busy(child_id)
            m = reg.send_to_child(_caller(ctx), child_id, [TextPart(type="text", text=message)])
            return Sent(message_id=m.id, queued=queued)

    @server.tool()
    async def list_children(ctx: Context) -> list[Session]:
        """Your children and their status: working, idle, waiting-on-parent, needs-me,
        done or failed."""
        with _tool_errors():
            return registry().children(_caller(ctx))

    @server.tool()
    async def send_to_parent(message: str, ctx: Context) -> Sent:
        """Message your parent, e.g. with the result of your task. It wakes your parent;
        to ask it something, use ask_parent instead."""
        with _tool_errors():
            caller = _caller(ctx)
            reg = registry()
            parent = reg.session(caller).parent_id
            if parent is None:
                raise RegistryError("you have no parent session; reply in your conversation")
            queued = reg.busy(parent)
            text = f"Message from child session {caller}: {message}"
            m = reg.send(caller, parent, [TextPart(type="text", text=text)])
            return Sent(message_id=m.id, queued=queued)

    @server.tool(description=f"Ask your parent a question. Returns right away; {END_TURN}")
    async def ask_parent(question: str, ctx: Context) -> Asked:
        with _tool_errors():
            return Asked(
                question_id=registry().ask_parent(_caller(ctx), question),
                instructions=f"Question delivered. Now {END_TURN}",
            )

    @server.tool()
    async def answer_child(question_id: str, answer: str, ctx: Context) -> Answered:
        """Answer a question one of your children asked. The answer arrives as the
        child's next message."""
        with _tool_errors():
            return Answered(message_id=registry().answer(_caller(ctx), question_id, answer).id)

    @server.tool()
    async def close_session(ctx: Context, status: str = "done") -> str:
        """Close this session, ending its work: status is done (the default) when it
        finished well, failed otherwise. Its token is revoked at once. A loop session
        closed done leaves the inbox on its own; a failed one stays for me to look at."""
        with _tool_errors():
            caller = _caller(ctx)
            registry().close(caller, caller, status)
            return f"session closed as {status}"

    @server.tool()
    async def share_link(
        url: str, ctx: Context, title: str | None = None, kind: str | None = None
    ) -> Message:
        """Post a link in your conversation, for something to open, such as a playlist
        you made. kind says what it points at, e.g. jellyfin-playlist."""
        with _tool_errors():
            return registry().share_link(_caller(ctx), url, title, kind)

    @server.tool()
    async def list_loops(ctx: Context) -> list[ListedLoop]:
        """Every loop: on each event from its source that one of its triggers matches,
        a loop starts a new top-level session with its prompt and the event."""
        with _tool_errors():
            _caller(ctx)
            return loops().loops()

    @server.tool()
    async def save_loop(loop: Loop, ctx: Context) -> Loop:
        """Create a loop, or replace the one with its name. Waits for me to approve.
        Loops seeded from the registry config cannot be changed."""
        with _tool_errors():
            loops().check_editable(loop.name)
            current = loops().get(loop.name)
            validate(loop, registry().harnesses, loops().sources)
            verb = "Replace" if current else "Create"
            action = f"{verb} loop {loop.name}:\n{loop.model_dump_json(indent=2)}"
            if current:
                action += f"\n\nwas:\n{current.model_dump_json(indent=2)}"
            await _approve(registry(), _caller(ctx), action)
            return loops().save(loop)

    @server.tool()
    async def delete_loop(name: str, ctx: Context) -> str:
        """Delete a loop. Waits for me to approve. Seeded loops cannot be deleted."""
        with _tool_errors():
            loops().check_editable(name)
            if loops().get(name) is None:
                raise NotFound(f"no loop {name!r}")
            await _approve(registry(), _caller(ctx), f"Delete loop {name}")
            loops().delete(name)
            return f"deleted loop {name}"

    @server.tool()
    async def load_skill(name: str, ctx: Context) -> str:
        """The instructions of one of your skills, by name."""
        with _tool_errors():
            reg = registry()
            skills = reg.skills.get(reg.session(_caller(ctx)).harness, {})
            if name not in skills:
                raise NotFound(f"no skill {name!r}; yours are: {', '.join(skills) or 'none'}")
            return skills[name].body

    server.streamable_http_app(
        streamable_http_path=PATH,
        stateless_http=True,
        json_response=True,
        # Agents reach the registry from sandboxes under other host names; the token is the guard.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server, _Authenticated(StreamableHTTPASGIApp(server.session_manager), registry)


class _Authenticated:
    """Rejects requests without a live session token before they reach MCP, and passes
    the token's session on to the tools in the request state."""

    def __init__(self, app: ASGIApp, registry: Callable[[], Registry]):
        self.app = app
        self.registry = registry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = _bearer(Headers(scope=scope))
        try:
            session_id = self.registry().authenticate(token or "")
        except Forbidden:
            response = JSONResponse(
                {"detail": "unknown session token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["session_id"] = session_id
        # The MCP SDK's own request spans then join the caller's trace.
        token = context.attach(self.registry().trace_context(session_id))
        try:
            await self.app(scope, receive, send)
        finally:
            context.detach(token)


async def _approve(registry: Registry, caller: str, action: str) -> None:
    if not await registry.request_approval(caller, action):
        raise Forbidden("denied by me")


def _caller(ctx: Context) -> str:
    return ctx.request_context.request.state.session_id


def _bearer(headers: Headers) -> str | None:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" and token else None


@contextmanager
def _tool_errors() -> Iterator[None]:
    try:
        yield
    except RegistryError as e:
        raise ToolError(f"{type(e).__name__}: {e}") from e
