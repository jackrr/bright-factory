import asyncio
import logging
import secrets
import uuid
from collections.abc import Mapping

from bright_protocol import (
    AnswerPart,
    Message,
    Part,
    QuestionPart,
    Session,
    StatusPart,
)

from bright_registry.bus import Bus, MessageEvent, SessionEvent
from bright_registry.harness import Harness, Turn
from bright_registry.store import Event, Question, Store, now

log = logging.getLogger(__name__)

ME = None
"""Wherever a session id is expected, ME (None) means me: the root parent of every tree."""

CLOSED = ("done", "failed")


class RegistryError(Exception):
    pass


class NotFound(RegistryError):
    pass


class Forbidden(RegistryError):
    pass


class Registry:
    def __init__(self, store: Store, harnesses: Mapping[str, Harness]):
        self.store = store
        self.harnesses = harnesses
        self.bus = Bus()
        self._turns: dict[str, asyncio.Task] = {}
        self._closing: set[asyncio.Task] = set()

    def resume(self) -> None:
        """Wakes every session with mail left over from a previous run."""
        for session_id in self.store.sessions_with_mail():
            self.wake(session_id)

    async def idle(self) -> None:
        while self._turns or self._closing:
            await asyncio.gather(
                *self._turns.values(), *self._closing, return_exceptions=True
            )

    async def shutdown(self) -> None:
        for task in self._turns.values():
            task.cancel()
        await self.idle()
        await asyncio.gather(*(h.aclose() for h in self.harnesses.values()))

    def issue_token(self, session_id: str) -> str:
        self.session(session_id)
        token = secrets.token_urlsafe(32)
        self.store.add_token(session_id, token)
        return token

    def authenticate(self, token: str) -> str:
        session_id = self.store.token_session(token)
        if session_id is None:
            raise Forbidden("unknown token")
        return session_id

    def session(self, session_id: str) -> Session:
        s = self.store.get_session(session_id)
        if s is None:
            raise NotFound(session_id)
        return s

    def children(self, session_id: str) -> list[Session]:
        return self.store.children(session_id)

    def tree(self, root_id: str) -> list[Session]:
        return [self.session(root_id), *self.store.descendants(root_id)]

    def transcript(self, session_id: str, after: int = 0) -> list[Event]:
        self.session(session_id)
        return self.store.events(session_id, after)

    def create_session(
        self,
        caller: str | None,
        *,
        harness: str,
        origin: str | None = None,
        parent_id: str | None = None,
        sandbox: str | None = None,
        model: str | None = None,
        task: list[Part] | None = None,
    ) -> Session:
        """A session caller's new session is always its own child. Me, schedules and
        scripts may name any parent, or default to me."""
        if harness not in self.harnesses:
            raise RegistryError(f"unknown harness {harness!r}")
        if caller is not ME:
            self.session(caller)
            if parent_id not in (None, caller):
                raise Forbidden("a session can only create its own children")
            parent_id, origin = caller, "agent"
        else:
            origin = origin or "me"
            if origin == "agent":
                raise RegistryError("agent sessions are created by their parent's token")
            if parent_id is not None:
                self.session(parent_id)
        s = Session(
            id=str(uuid.uuid4()),
            parent_id=parent_id,
            origin=origin,
            harness=harness,
            sandbox=sandbox,
            model=model,
            trace_id=secrets.token_hex(16),
            status="idle",
            created_at=now(),
        )
        self.store.insert_session(s)
        self.bus.publish(SessionEvent(s))
        if task:
            self._deliver(s.id, task, sender_id=caller)
        return s

    def send(self, caller: str | None, to_id: str, parts: list[Part]) -> None:
        self._check_reach(caller, to_id)
        self._deliver(to_id, parts, sender_id=caller)

    def ask_parent(self, caller: str, text: str) -> str:
        asker = self.session(caller)
        target = self._live_ancestor(asker.parent_id)
        question = Question(str(uuid.uuid4()), caller, target, text, None)
        self.store.insert_question(question)
        part = QuestionPart(
            type="question", question_id=question.id, session_id=caller, text=text
        )
        self._append(caller, "agent", [part], sender_id=caller)
        self._route_question(question, part)
        return question.id

    def answer(self, caller: str | None, question_id: str, text: str) -> None:
        q = self.store.get_question(question_id)
        if q is None:
            raise NotFound(question_id)
        if caller is not ME and q.target_id != caller:
            raise Forbidden("question was not asked of the caller")
        if q.answer is not None:
            raise RegistryError("question already answered")
        self.store.answer_question(question_id, text)
        self._deliver(
            q.asker_id,
            [AnswerPart(type="answer", question_id=question_id, text=text)],
            sender_id=caller,
        )

    def close(self, caller: str | None, session_id: str, status: str = "done") -> None:
        if status not in CLOSED:
            raise RegistryError(f"cannot close a session as {status!r}")
        s = self.session(session_id)
        if caller not in (ME, session_id, s.parent_id):
            raise Forbidden("only me, the session or its parent can close it")
        self._set_status(session_id, status, notify_parent=caller != s.parent_id)

    def wake(self, session_id: str) -> None:
        if session_id not in self._turns:
            self._turns[session_id] = asyncio.create_task(self._run(session_id))

    async def _run(self, session_id: str) -> None:
        try:
            while True:
                ids, events = self.store.take_mailbox(session_id)
                if not ids:
                    return
                for e in events:
                    self.bus.publish(MessageEvent(e.seq, e.message))
                self._set_status(session_id, "working")
                try:
                    await self._turn(session_id, [e.message for e in events])
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("turn failed for session %s", session_id)
                    self.store.ack_mailbox(ids)
                    self._set_status(session_id, "failed")
                    return
                self.store.ack_mailbox(ids)
                if self.session(session_id).status.root == "working":
                    self._set_status(session_id, "idle")
        finally:
            del self._turns[session_id]
            s = self.session(session_id)
            if s.status.root in CLOSED:
                self._release(s)

    async def _turn(self, session_id: str, prompt: list[Message]) -> None:
        session = self.session(session_id)
        prompt_ids = {m.id for m in prompt}
        await self.harnesses[session.harness].run_turn(
            Turn(
                session=session,
                prompt=prompt,
                history=lambda: [
                    e.message
                    for e in self.store.events(session_id)
                    if e.message.id not in prompt_ids
                ],
                emit=lambda parts: self._append(
                    session_id, "agent", parts, sender_id=session_id
                ),
                issue_token=lambda: self.issue_token(session_id),
                agent_session_id=self.store.agent_session_id(session_id),
                set_agent_session_id=lambda a: self.store.set_agent_session_id(
                    session_id, a
                ),
            )
        )

    def _check_reach(self, caller: str | None, target_id: str) -> None:
        target = self.session(target_id)
        if caller is ME:
            return
        if target.parent_id != caller and self.session(caller).parent_id != target_id:
            raise Forbidden("a session can only reach its parent and its own children")

    def _live_ancestor(self, session_id: str | None) -> str | None:
        while session_id is not ME:
            s = self.session(session_id)
            if s.status.root not in CLOSED:
                return session_id
            session_id = s.parent_id
        return ME

    def _route_question(self, q: Question, part: QuestionPart) -> None:
        if q.target_id is ME:
            self._set_status(q.asker_id, "needs-me")
        else:
            self._set_status(q.asker_id, "waiting-on-parent")
            self._deliver(q.target_id, [part], sender_id=q.asker_id)

    def _set_status(
        self, session_id: str, status: str, notify_parent: bool = True
    ) -> None:
        if self.session(session_id).status.root == status:
            return
        self.store.set_status(session_id, status)
        s = self.session(session_id)
        self.bus.publish(SessionEvent(s))
        if status in CLOSED:
            self._on_closed(s, notify_parent)

    def _on_closed(self, s: Session, notify_parent: bool) -> None:
        for q in self.store.open_questions_for(s.id):
            q = Question(q.id, q.asker_id, self._live_ancestor(s.parent_id), q.text, None)
            self.store.retarget_question(q.id, q.target_id)
            self._route_question(
                q,
                QuestionPart(
                    type="question", question_id=q.id, session_id=q.asker_id, text=q.text
                ),
            )
        if notify_parent and s.parent_id is not ME:
            self._deliver(
                s.parent_id,
                [StatusPart(type="status", session_id=s.id, status=s.status.root)],
                sender_id=None,
                role="system",
            )
        if s.id not in self._turns:
            self._release(s)

    def _release(self, s: Session) -> None:
        if harness := self.harnesses.get(s.harness):
            task = asyncio.get_running_loop().create_task(harness.close(s.id))
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    def _message(
        self, session_id: str, role: str, parts: list[Part], sender_id: str | None
    ) -> Message:
        return Message(
            id=str(uuid.uuid4()),
            session_id=session_id,
            role=role,
            sender_id=sender_id,
            created_at=now(),
            parts=parts,
        )

    def _append(
        self, session_id: str, role: str, parts: list[Part], sender_id: str | None
    ) -> None:
        m = self._message(session_id, role, parts, sender_id)
        self.bus.publish(MessageEvent(self.store.append_event(m), m))

    def _deliver(
        self,
        session_id: str,
        parts: list[Part],
        sender_id: str | None,
        role: str = "user",
    ) -> None:
        self.store.enqueue(self._message(session_id, role, parts, sender_id))
        self.wake(session_id)
