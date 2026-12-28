import asyncio
import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

from bright_protocol import (
    AnswerPart,
    ApprovalPart,
    LinkPart,
    Message,
    MessageEvent,
    Part,
    QuestionPart,
    ReadEvent,
    Session,
    SessionEvent,
    StatusPart,
    TextDeltaEvent,
)
from opentelemetry import context
from opentelemetry.trace import Link

from bright_registry import tracing
from bright_registry.bus import Bus
from bright_registry.harness import Harness, Turn, TurnCutOff, message_text, no_env
from bright_registry.skills import Skill
from bright_registry.store import Event, Question, Store, now

log = logging.getLogger(__name__)

ME = None
"""Wherever a session id is expected, ME (None) means me: the root parent of every tree."""

CLOSED = ("done", "failed")

NEEDS_INPUT = ("needs-me", "waiting-on-parent")
"""Sessions in these statuses wait on someone else, not on a turn of their own."""

SWEEP_INTERVAL = 60.0
"""How often the sweeper looks for sessions stuck between turns."""

QUEUED = (
    "[Sent while you were still working on your previous turn, before your last reply. "
    "It may already be covered by what happened since.]"
)
INTERRUPTED = "[Sent to interrupt your previous turn, which was stopped early.]"


class RegistryError(Exception):
    pass


class NotFound(RegistryError):
    pass


class Forbidden(RegistryError):
    pass


@dataclass
class _Approval:
    session_id: str
    part: ApprovalPart
    decision: asyncio.Future[bool]


class Registry:
    def __init__(
        self,
        store: Store,
        harnesses: Mapping[str, Harness],
        default_harness: str | None = None,
    ):
        self.store = store
        self.harnesses = harnesses
        self.default_harness = default_harness or next(iter(harnesses), None)
        self.bus = Bus()
        self._turns: dict[str, asyncio.Task] = {}
        self._approvals: dict[str, _Approval] = {}
        self._asks: dict[str, asyncio.Future[str | None]] = {}
        self._closing: set[asyncio.Task] = set()
        self._turn_contexts: dict[str, context.Context] = {}
        self._halted: set[str] = set()
        self._sweeping: asyncio.Task | None = None
        self.session_env: Callable[[Session], Awaitable[Mapping[str, str]]] = no_env
        """Variables for a session's agent process beyond its harness's own."""
        self.on_turn_end: Callable[[str], None] | None = None
        """Called with a session's id once its turn task has finished, so others can
        react to it no longer being busy."""
        self.skills: Mapping[str, Mapping[str, Skill]] = {}
        """Each harness's skills, by name."""

    def resume(self) -> None:
        """Wakes every session a previous run left mid-turn: those with mail left
        over in their mailbox, and those still marked working, whose turn the kill
        took with it. One left working with no mail only has its status settled."""
        for session_id in self.store.sessions_with_mail():
            self.wake(session_id)
        for s in self.store.sessions_with_status("working"):
            self.wake(s.id)

    def sweep(self) -> None:
        """Kicks sessions stuck between turns: mail no turn is taking, or a working
        status with no turn behind it. Sessions that are closed or waiting on
        someone are left alone."""
        with_mail = set(self.store.sessions_with_mail())
        for s in self.store.sessions():
            if self.busy(s.id) or s.status.root in CLOSED or s.status.root in NEEDS_INPUT:
                continue
            if s.id in with_mail:
                self.wake(s.id)
            elif s.status.root == "working":
                self._settle(s.id)

    def start_sweeping(self, interval: float = SWEEP_INTERVAL) -> None:
        """Starts the periodic sweep that kicks sessions stuck between turns."""
        self._sweeping = asyncio.create_task(self._sweep_every(interval))

    async def _sweep_every(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                self.sweep()
            except Exception:
                log.exception("sweeping stuck sessions failed")

    async def idle(self) -> None:
        while self._turns or self._closing:
            await asyncio.gather(
                *self._turns.values(), *self._closing, return_exceptions=True
            )

    async def shutdown(self) -> None:
        if self._sweeping is not None:
            self._sweeping.cancel()
            await asyncio.gather(self._sweeping, return_exceptions=True)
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

    def root(self, session_id: str) -> Session:
        s = self.session(session_id)
        while s.parent_id is not ME:
            s = self.session(s.parent_id)
        return s

    def attention(self, tree: list[Session]) -> str:
        """Attention of the conversation whose session and descendants are tree."""
        statuses = {s.status.root for s in tree}
        if "needs-me" in statuses:
            return "needs-me"
        if statuses & {"working", "waiting-on-parent"} or any(
            self.busy(s.id) for s in tree
        ):
            return "working"
        return "failed" if tree[0].status.root == "failed" else "done"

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
        """A session caller's new session is always its own child. Me, loops and
        scripts may name any parent, or default to me."""
        if harness not in self.harnesses:
            raise RegistryError(f"unknown harness {harness!r}")
        if caller is not ME:
            self._open_caller(caller)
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
            status="idle",
            created_at=now(),
        )
        self.store.insert_session(s)
        tracing.session_created(s)
        self.bus.publish(SessionEvent(type="session", session=s))
        if task:
            self._deliver(s.id, task, sender_id=caller)
        return s

    def send(self, caller: str | None, to_id: str, parts: list[Part]) -> Message:
        self._check_reach(caller, to_id)
        self._check_open(caller, to_id)
        return self._deliver(to_id, parts, sender_id=caller)

    def send_to_child(self, caller: str, child_id: str, parts: list[Part]) -> Message:
        if self.session(child_id).parent_id != caller:
            raise Forbidden(f"session {child_id} is not your child")
        return self.send(caller, child_id, parts)

    def ask_parent(self, caller: str, text: str) -> str:
        asker = self._open_caller(caller)
        target = asker.parent_id
        if target is not ME and self.session(target).status.root in CLOSED:
            target = ME
        return self._ask(caller, target, text)

    async def ask_me(
        self, session_id: str, text: str, options: Sequence[str] = ()
    ) -> str | None:
        """Asks me a question mid-turn and waits for the answer. Like an approval, it
        lasts only as long as the turn: unanswered, it is dropped with it (None)."""
        answer: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        question_id = self._ask(session_id, ME, text, options, answer)
        try:
            return await answer
        finally:
            del self._asks[question_id]
            if self.question(question_id).answer is None:
                self.store.drop_question(question_id)
                self._settle(session_id)

    def _ask(
        self,
        asker_id: str,
        target: str | None,
        text: str,
        options: Sequence[str] = (),
        answer: asyncio.Future[str | None] | None = None,
    ) -> str:
        question = Question(str(uuid.uuid4()), asker_id, target, text, None)
        self.store.insert_question(question)
        if answer is not None:
            self._asks[question.id] = answer
        part = QuestionPart(
            type="question",
            question_id=question.id,
            session_id=asker_id,
            text=text,
            **({"options": list(options)} if options else {}),
        )
        with tracing.span(
            "question sent",
            self.trace_context(asker_id),
            span_id=tracing.question_span_id(question.id),
            attributes={
                "session.id": asker_id,
                "bright.question.id": question.id,
                "bright.question.target_id": target or "me",
                "input.value": text,
            },
        ) as span:
            self.store.set_question_trace_id(question.id, tracing.span_trace_id(span))
            self._append(asker_id, "agent", [part], sender_id=asker_id)
            if target is not ME:
                self._deliver(target, [part], sender_id=asker_id)
            self._settle(asker_id)
        return question.id

    def question(self, question_id: str) -> Question:
        q = self.store.get_question(question_id)
        if q is None:
            raise NotFound(question_id)
        return q

    def share_link(
        self, caller: str, url: str, title: str | None = None, kind: str | None = None
    ) -> Message:
        self._open_caller(caller)
        link = LinkPart(type="link", url=url, title=title, kind=kind)
        return self._append(caller, "agent", [link], sender_id=caller)

    def answer(self, caller: str | None, question_id: str, text: str) -> Message:
        q = self.question(question_id)
        if caller is not ME and q.target_id != caller:
            raise Forbidden("question was not asked of the caller")
        if q.answer is not None:
            raise RegistryError("question already answered")
        self._check_open(caller, q.asker_id)
        with tracing.span(
            "question answered",
            tracing.remote(
                # The question's own trace, so the answer joins its span; the asker's
                # latest turn's trace for questions from before trace ids were stored.
                q.trace_id or self.session(q.asker_id).trace_id,
                tracing.question_span_id(question_id),
            ),
            links=tracing.current_links(),
            attributes={
                "session.id": q.asker_id,
                "bright.question.id": question_id,
                "bright.question.answered_by": caller or "me",
                "output.value": text,
            },
        ):
            self.store.answer_question(question_id, text)
            part = AnswerPart(type="answer", question_id=question_id, text=text)
            waiting = self._asks.get(question_id)
            if waiting is None or waiting.done():
                return self._deliver(q.asker_id, [part], sender_id=caller)
            waiting.set_result(text)
            m = self._append(q.asker_id, "user", [part], sender_id=caller)
            self._settle(q.asker_id)
            return m

    async def request_approval(
        self, session_id: str, action: str, tool_call_id: str | None = None
    ) -> bool:
        """Asks me to approve an action mid-turn and waits for the decision. Approvals
        live only as long as the turn: an unanswered one is dropped with it."""
        approval_id = str(uuid.uuid4())
        part = ApprovalPart(
            type="approval",
            approval_id=approval_id,
            action=action,
            **({"tool_call_id": tool_call_id} if tool_call_id else {}),
        )
        decision = asyncio.get_running_loop().create_future()
        self._approvals[approval_id] = _Approval(session_id, part, decision)
        try:
            self._append(session_id, "agent", [part], sender_id=session_id)
            self._settle(session_id)
            return await decision
        finally:
            del self._approvals[approval_id]

    def decide(self, session_id: str, approval_id: str, decision: str) -> Message:
        a = self._approvals.get(approval_id)
        if a is None or a.session_id != session_id:
            raise NotFound(f"no pending approval {approval_id} in session {session_id}")
        if a.decision.done():
            raise RegistryError("approval already decided")
        a.decision.set_result(decision == "approved")
        m = self._append(
            session_id,
            "user",
            [a.part.model_copy(update={"decision": decision})],
            sender_id=ME,
        )
        self._settle(session_id)
        return m

    def mark_read(self, session_id: str, seq: int | None = None) -> None:
        """Moves the read cursor forward to seq, or to the end of the transcript."""
        self.session(session_id)
        if seq is None:
            seq = self.store.last_seq([session_id]) or 0
            if seq <= self.store.read_seq(session_id):
                return
        self.store.mark_read(session_id, seq)
        self.bus.publish(
            ReadEvent(type="read", session_id=session_id, seq=self.store.read_seq(session_id))
        )

    async def halt(self, session_id: str) -> None:
        """Stops the running turn of the session and of every session under it. Each
        agent ends its turn early, keeping what it said so far, its pending
        approvals are denied and its questions to me dropped."""
        for s in self.tree(session_id):
            if not self.busy(s.id):
                continue
            self._halted.add(s.id)
            await self.harnesses[s.harness].cancel(s.id)
            for approval_id, a in list(self._approvals.items()):
                if a.session_id == s.id and not a.decision.done():
                    self.decide(s.id, approval_id, "denied")
            for q in self.store.open_questions_from(s.id):
                if (waiting := self._asks.get(q.id)) and not waiting.done():
                    waiting.set_result(None)

    def archive(self, session_id: str, archived: bool = True) -> None:
        """Archives the conversation the session is in, leaving it out of the inbox."""
        root = self.root(session_id)
        self.store.set_archived(root.id, archived)
        self.bus.publish(SessionEvent(type="session", session=root))

    def close(self, caller: str | None, session_id: str, status: str = "done") -> None:
        if status not in CLOSED:
            raise RegistryError(f"cannot close a session as {status!r}")
        s = self.session(session_id)
        if caller not in (ME, session_id, s.parent_id):
            raise Forbidden("only me, the session or its parent can close it")
        self._set_status(session_id, status, notify_parent=caller != s.parent_id)

    def busy(self, session_id: str) -> bool:
        """A turn is running, so new mail waits for the next one."""
        return session_id in self._turns

    def trace_context(self, session_id: str) -> context.Context:
        """Where a span of the session's work belongs: under the current span if that
        is in the session's trace, else under its running turn, else under its latest
        turn's root."""
        s = self.session(session_id)
        if tracing.in_trace(s.trace_id):
            return context.get_current()
        return self._turn_contexts.get(s.id) or tracing.session_root(s.trace_id)

    def wake(self, session_id: str) -> None:
        if session_id not in self._turns:
            self._turns[session_id] = asyncio.create_task(
                self._run(session_id, tracing.current_links())
            )

    async def _run(self, session_id: str, woken_by: Sequence[Link]) -> None:
        """Runs the session's mailbox: each batch of mail is one turn, its own trace.
        The wake's links go on the first turn's root span."""
        links = woken_by
        note: str | None = None
        try:
            while True:
                ids, events = self.store.take_mailbox(session_id)
                if not ids:
                    return
                for e in events:
                    self.bus.publish(message_event(e.seq, e.message))
                self._set_status(session_id, "working")
                try:
                    await self._turn(session_id, [e.message for e in events], note, links)
                except asyncio.CancelledError:
                    raise
                except TurnCutOff as e:
                    # The agent was cut off mid-turn — stopped without the user asking
                    # it to, e.g. a rebuild killed it — so the turn ended with no reply.
                    # Keep the mail unacked: resume()/sweep() re-runs the turn rather
                    # than the message being silently dropped.
                    log.warning(
                        "session %s: %s; keeping its mail to re-run the turn", session_id, e
                    )
                    return
                except Exception:
                    log.exception("turn failed for session %s", session_id)
                    self.store.ack_mailbox(ids)
                    self._set_status(session_id, "failed")
                    return
                self.store.ack_mailbox(ids)
                note = INTERRUPTED if session_id in self._halted else QUEUED
                self._halted.discard(session_id)
                links = ()
        finally:
            del self._turns[session_id]
            if self.on_turn_end is not None:
                self.on_turn_end(session_id)
            self._halted.discard(session_id)
            s = self.session(session_id)
            if s.status.root in CLOSED:
                self._release(s)
            else:
                self._settle(session_id)

    async def _turn(
        self,
        session_id: str,
        prompt: list[Message],
        note: str | None = None,
        links: Sequence[Link] = (),
    ) -> None:
        """One turn is its own trace, rooted at its invoke_agent span carrying the
        prompt and the replies, so Phoenix's turns view shows every turn with its
        input and output. The session's trace_id names its latest turn's trace."""
        trace_id = tracing.new_trace_id()
        self.store.set_trace_id(session_id, trace_id)
        session = self.session(session_id)
        prompt_ids = {m.id for m in prompt}
        replies: list[str] = []

        def emit(parts: list[Part]) -> None:
            m = self._append(session_id, "agent", parts, sender_id=session_id)
            replies.append(message_text(m))

        turn = Turn(
            session=session,
            prompt=prompt,
            history=lambda: [
                e.message
                for e in self.store.events(session_id)
                if e.message.id not in prompt_ids
            ],
            emit=emit,
            emit_delta=lambda text: self.bus.publish(
                TextDeltaEvent(type="text-delta", session_id=session_id, text=text)
            ),
            emit_tool_call=self.bus.publish,
            request_approval=lambda action, tool_call_id: self.request_approval(
                session_id, action, tool_call_id
            ),
            ask=lambda text, options: self.ask_me(session_id, text, options),
            issue_token=lambda: self.issue_token(session_id),
            agent_session_id=self.store.agent_session_id(session_id),
            set_agent_session_id=lambda a: self.store.set_agent_session_id(
                session_id, a
            ),
            note=note,
            env=lambda: self.session_env(session),
        )
        with tracing.span(
            f"invoke_agent {session.harness}",
            context.Context(),
            trace_id=trace_id,
            span_id=tracing.root_span_id(trace_id),
            links=links,
            attributes={
                **tracing.session_attributes(session),
                "gen_ai.operation.name": "invoke_agent",
                "openinference.span.kind": "AGENT",
                "input.value": "\n\n".join(message_text(m) for m in prompt),
            },
        ) as span:
            self._turn_contexts[session_id] = context.get_current()
            try:
                await self.harnesses[session.harness].run_turn(turn)
            finally:
                del self._turn_contexts[session_id]
                if replies:
                    span.set_attribute("output.value", "\n\n".join(replies))

    def _check_reach(self, caller: str | None, target_id: str) -> None:
        target = self.session(target_id)
        if caller is ME:
            return
        if target.parent_id != caller and self.session(caller).parent_id != target_id:
            raise Forbidden("a session can only reach its parent and its own children")

    def _check_open(self, caller: str | None, target_id: str) -> None:
        """Only me can reopen a closed session by messaging it."""
        target = self.session(target_id)
        if caller is not ME and target.status.root in CLOSED:
            raise RegistryError(f"session {target_id} is closed ({target.status.root})")

    def _open_caller(self, caller: str) -> Session:
        s = self.session(caller)
        if s.status.root in CLOSED:
            raise Forbidden(f"session {caller} is closed")
        return s

    def _settle(self, session_id: str) -> None:
        """Sets an open session's status from what it is waiting on."""
        if self.session(session_id).status.root in CLOSED:
            return
        asked = self.store.open_questions_from(session_id)
        if any(
            a.session_id == session_id and not a.decision.done()
            for a in self._approvals.values()
        ) or any(q.target_id is ME for q in asked):
            status = "needs-me"
        elif asked:
            status = "waiting-on-parent"
        elif session_id in self._turns:
            status = "working"
        else:
            status = "idle"
        self._set_status(session_id, status)

    def _set_status(
        self, session_id: str, status: str, notify_parent: bool = True
    ) -> None:
        if self.session(session_id).status.root == status:
            return
        self.store.set_status(session_id, status)
        s = self.session(session_id)
        self.bus.publish(SessionEvent(type="session", session=s))
        if status in CLOSED:
            self._on_closed(s, notify_parent)

    def _on_closed(self, s: Session, notify_parent: bool) -> None:
        self.store.revoke_tokens(s.id)
        for q in self.store.open_questions_for(s.id):
            self.store.retarget_question(q.id, ME)
            self._settle(q.asker_id)
        if (
            notify_parent
            and s.parent_id is not ME
            and self.session(s.parent_id).status.root not in CLOSED
        ):
            self._deliver(
                s.parent_id,
                [StatusPart(type="status", session_id=s.id, status=s.status.root)],
                sender_id=None,
                role="system",
            )
        if s.status.root == "done" and s.origin.root == "loop":
            # A loop session that finished well leaves the inbox on its own;
            # a failed one stays for me to look at.
            self.archive(s.id)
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
            created_at=now(),
            parts=parts,
            **({"sender_id": sender_id} if sender_id else {}),
        )

    def _append(
        self, session_id: str, role: str, parts: list[Part], sender_id: str | None
    ) -> Message:
        m = self._message(session_id, role, parts, sender_id)
        self.bus.publish(message_event(self.store.append_event(m), m))
        return m

    def _deliver(
        self,
        session_id: str,
        parts: list[Part],
        sender_id: str | None,
        role: str = "user",
    ) -> Message:
        m = self._message(session_id, role, parts, sender_id)
        self.store.enqueue(m)
        self.wake(session_id)
        return m


def message_event(seq: int, message: Message) -> MessageEvent:
    return MessageEvent(type="message", seq=seq, message=message)
