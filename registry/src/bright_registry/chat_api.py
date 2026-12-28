from collections.abc import AsyncIterator
from typing import Annotated
from uuid import uuid4

from bright_protocol import (
    Conversation,
    DecideRequest,
    FilePart,
    Harnesses,
  Inbox,
  LoopRun,
  Loops,
  Message,
  MessageEvent,
  ReadEvent,
  ReadRequest,
  SendRequest,
  SendResponse,
  Session,
  SessionEvent,
  StartRequest,
  TextDeltaEvent,
  TextPart,
  ToolCallEvent,
  Tracing,
  Transcript,
)
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.sse import EventSourceResponse, ServerSentEvent

from bright_registry.bus import BusEvent
from bright_registry.registry import (
    ME,
    Forbidden,
    NotFound,
    Registry,
    RegistryError,
    message_event,
)

ATTENTION = ["needs-me", "working", "failed", "done"]
LOOP_RUNS = 20
MAX_PHOTO_BYTES = 10 * 1024 * 1024


def _registry(request: Request) -> Registry:
    return request.app.state.registry


Reg = Annotated[Registry, Depends(_registry)]


async def _device(
    registry: Reg,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
) -> str:
    name = creds and registry.store.token_device(creds.credentials)
    if not name:
        raise HTTPException(401, "unknown device token", {"WWW-Authenticate": "Bearer"})
    return name


async def _existing(session_id: str, registry: Reg) -> Session:
    return registry.session(session_id)


router = APIRouter(prefix="/api/v1", dependencies=[Depends(_device)])
EXCLUDE_UNSET = {"response_model_exclude_unset": True}


def mount(app: FastAPI) -> None:
    app.include_router(router)
    for error, status in ((NotFound, 404), (Forbidden, 403), (RegistryError, 400)):
        app.add_exception_handler(error, _handler(status))


def _handler(status: int):
    async def handle(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=status)

    return handle


@router.get("/inbox", **EXCLUDE_UNSET)
async def inbox(registry: Reg, archived: bool = False) -> Inbox:
    conversations = [conversation(registry, s) for s in registry.store.roots(archived)]
    conversations.sort(
        key=lambda c: (ATTENTION.index(c.attention.root), -(c.last_seq or 0))
    )
    return Inbox(conversations=conversations)


@router.get("/harnesses")
async def harnesses(registry: Reg) -> Harnesses:
    return Harnesses(harnesses=list(registry.harnesses), default=registry.default_harness)


@router.get("/tracing")
async def tracing(request: Request) -> Tracing:
    return Tracing(ui_url=request.app.state.trace_ui_url)


@router.get("/loops", **EXCLUDE_UNSET)
async def loops(request: Request, registry: Reg) -> Loops:
    listed = request.app.state.loops.loops()
    return Loops(
        loops=[
            {
                **loop.model_dump(),
                "runs": [
                    LoopRun(key=key, session=s)
                    for key, id in registry.store.loop_runs(loop.name, LOOP_RUNS)
                    if (s := registry.store.get_session(id))
                ],
            }
            for loop in listed
        ]
    )


@router.post("/sessions", status_code=201, **EXCLUDE_UNSET)
async def start(req: StartRequest, registry: Reg) -> Session:
    harness = req.harness or registry.default_harness
    if harness is None:
        raise RegistryError("no harness is configured")
    return registry.create_session(
        ME,
        harness=harness,
        model=req.model,
        sandbox=req.sandbox,
        task=req.parts,
    )


@router.get("/sessions/{session_id}", **EXCLUDE_UNSET)
async def get_conversation(session: Annotated[Session, Depends(_existing)], registry: Reg) -> Conversation:
    return conversation(registry, session)


@router.get("/sessions/{session_id}/transcript", **EXCLUDE_UNSET)
async def transcript(session_id: str, registry: Reg, after: int = 0) -> Transcript:
    return Transcript(
        events=[message_event(e.seq, e.message) for e in registry.transcript(session_id, after)]
    )


@router.get("/sessions/{session_id}/stream", response_class=EventSourceResponse)
async def stream(
    session: Annotated[Session, Depends(_existing)],
    registry: Reg,
    after: int = 0,
    last_event_id: Annotated[int | None, Header()] = None,
) -> AsyncIterator[ServerSentEvent]:
    """The session's transcript after a seq, then its messages, text deltas and the
    status of every session in its tree, live."""
    async for event in session_events(registry, session.id, max(after, last_event_id or 0)):
        yield _sse(event)


@router.get("/stream", response_class=EventSourceResponse)
async def stream_all(registry: Reg) -> AsyncIterator[ServerSentEvent]:
    """Every session and read event, live, to keep an inbox current."""
    with registry.bus.subscribe() as live:
        async for event in live:
            if isinstance(event, SessionEvent | ReadEvent):
                yield _sse(event)


@router.post("/sessions/{session_id}/messages", **EXCLUDE_UNSET)
async def send(session_id: str, req: SendRequest, registry: Reg) -> SendResponse:
    """Replying reads the session's transcript up to now."""
    registry.session(session_id)
    queued = registry.busy(session_id)
    if req.question_id is None:
        message = registry.send(ME, session_id, req.parts)
    else:
        q = registry.question(req.question_id)
        if q.asker_id != session_id:
            raise RegistryError(f"question {q.id} was not asked by session {session_id}")
        text = "\n\n".join(p.root.text for p in req.parts if p.root.type == "text")
        message = registry.answer(ME, q.id, text)
    registry.mark_read(session_id)
    return SendResponse(message=message, queued=queued)


@router.post("/sessions/{session_id}/photo", **EXCLUDE_UNSET)
async def send_photo(
    session_id: str,
    registry: Reg,
    file: Annotated[UploadFile, File()],
    text: Annotated[str | None, Form()] = None,
) -> SendResponse:
    """Attaches a photo to a message, optionally with text. The photo is stored by the
    registry and the message carries a file part pointing at it."""
    registry.session(session_id)
    media_type = file.content_type or ""
    if not media_type.startswith("image/"):
        raise RegistryError("only images can be attached")
    data = await file.read()
    if not data:
        raise RegistryError("the photo is empty")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(413, f"the photo is larger than {MAX_PHOTO_BYTES // (1024 * 1024)} MB")
    photo_id = uuid4().hex
    registry.store.add_photo(photo_id, media_type, data)
    part = FilePart(
        type="file",
        name=file.filename or "photo",
        url=f"/api/v1/photos/{photo_id}",
        media_type=media_type,
    )
    parts = [TextPart(type="text", text=text.strip()), part] if text and text.strip() else [part]
    queued = registry.busy(session_id)
    message = registry.send(ME, session_id, parts)
    registry.mark_read(session_id)
    return SendResponse(message=message, queued=queued)


@router.get("/photos/{photo_id}")
async def photo(photo_id: str, registry: Reg) -> Response:
    stored = registry.store.get_photo(photo_id)
    if stored is None:
        raise NotFound(f"no photo {photo_id}")
    media_type, data = stored
    return Response(
        data,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.post("/sessions/{session_id}/approvals/{approval_id}", **EXCLUDE_UNSET)
async def decide(session_id: str, approval_id: str, req: DecideRequest, registry: Reg) -> Message:
    message = registry.decide(session_id, approval_id, req.decision)
    registry.mark_read(session_id)
    return message


@router.post("/sessions/{session_id}/read", status_code=204)
async def mark_read(session_id: str, req: ReadRequest, registry: Reg) -> Response:
    registry.mark_read(session_id, req.seq)
    return Response(status_code=204)


@router.post("/sessions/{session_id}/halt", status_code=204)
async def halt(session_id: str, registry: Reg) -> Response:
    await registry.halt(session_id)
    return Response(status_code=204)


@router.post("/sessions/{session_id}/archive", status_code=204)
async def archive(session_id: str, registry: Reg) -> Response:
    registry.archive(session_id)
    return Response(status_code=204)


@router.delete("/sessions/{session_id}/archive", status_code=204)
async def unarchive(session_id: str, registry: Reg) -> Response:
    registry.archive(session_id, archived=False)
    return Response(status_code=204)


def conversation(registry: Registry, session: Session) -> Conversation:
    tree = registry.store.descendants(session.id)
    read = registry.store.read_seq(session.id)
    root = registry.root(session.id)
    loop, loop_key = registry.store.loop_of(root.id) or (None, None)
    return Conversation(
        session=session,
        tree=tree,
        attention=registry.attention([session, *tree]),
        last_seq=registry.store.last_seq([session.id, *(s.id for s in tree)]),
        read_seq=read,
        unread=(registry.store.last_seq_not_from_me(session.id) or 0) > read,
        archived=registry.store.archived(root.id),
        loop=loop,
        loop_key=loop_key,
    )


async def session_events(
    registry: Registry, session_id: str, after: int
) -> AsyncIterator[BusEvent]:
    with registry.bus.subscribe() as live:
        tree = {session_id, *(s.id for s in registry.store.descendants(session_id))}
        last = after
        for e in registry.transcript(session_id, after):
            last = e.seq
            yield message_event(e.seq, e.message)
        async for event in live:
            match event:
                case MessageEvent() if event.message.session_id == session_id:
                    if event.seq > last:
                        last = event.seq
                        yield event
                case SessionEvent() if {event.session.id, event.session.parent_id} & tree:
                    tree.add(event.session.id)
                    yield event
                case TextDeltaEvent() | ToolCallEvent() | ReadEvent() if (
                    event.session_id == session_id
                ):
                    yield event


def _sse(event: BusEvent) -> ServerSentEvent:
    return ServerSentEvent(
        raw_data=event.model_dump_json(exclude_unset=True),
        event=event.type,
        id=str(event.seq) if isinstance(event, MessageEvent) else None,
    )
