import asyncio
import json
import logging
import re
import string
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from bright_protocol import Session, TextPart
from pydantic import BaseModel, Field

from bright_registry.registry import ME, Forbidden, Registry, RegistryError
from bright_registry.store import Store

log = logging.getLogger(__name__)


class Trigger(BaseModel):
    event: str = Field(description="The source's event type, e.g. pull_request.opened.")
    match: dict[str, str] = Field(
        default_factory=dict,
        description="Event field -> regex the field's value must contain (re.search).",
    )
    dedup: str = Field(
        default="{id}",
        description="Template over the event's fields: an event whose key this loop "
        "has already run for starts no session. E.g. {repo}#{number} runs once per PR.",
    )
    concurrency: str | None = Field(
        default=None,
        description="Template like dedup: an event starts no session while a session this "
        "loop started for the same key has a turn running. E.g. {repo}#{number} runs one "
        "session per PR at a time.",
    )


class Loop(BaseModel):
    name: str
    source: str = Field(description="Where its events come from, e.g. github.")
    triggers: list[Trigger] = Field(
        description="The first trigger an event matches starts a session."
    )
    prompt: str = Field(description="The session's task; the event's fields follow it.")
    harness: str | None = Field(default=None, description="Default: the registry's.")
    model: str | None = None
    max_concurrent: int | None = Field(
        default=None,
        ge=1,
        description="At most this many sessions the loop started may run a turn at once; "
        "None means no cap.",
    )
    rerun_when_archived: bool = Field(
        default=False,
        description="Archiving a session the loop started frees its dedup key, so the next "
        "event for it starts another session.",
    )
    enabled: bool = True


class ListedLoop(Loop):
    seeded: bool = Field(
        description="Set in the registry config, which alone can change or delete it."
    )


@dataclass(frozen=True)
class SourceEvent:
    source: str
    at: datetime
    """When it happened: a loop only runs for events after it was first saved."""
    fields: Mapping[str, str]
    """Always includes type and id. id is the same however the source heard of it,
    e.g. by webhook or by polling."""

    @property
    def type(self) -> str:
        return self.fields["type"]

    def to_json(self) -> str:
        return json.dumps(
            {"source": self.source, "at": self.at.isoformat(), "fields": dict(self.fields)}
        )

    @classmethod
    def from_json(cls, raw: str) -> "SourceEvent":
        d = json.loads(raw)
        return cls(d["source"], datetime.fromisoformat(d["at"]), d["fields"])


Emit = Callable[[SourceEvent], None]


class Source(Protocol):
    fields: Collection[str]
    """The fields its events carry, for checking triggers."""

    async def run(self, emit: Emit) -> None:
        """Emits events until cancelled, e.g. by polling."""
        ...

    async def session_env(self, event: SourceEvent) -> Mapping[str, str]:
        """Variables for the agent of a session the event started, e.g. a token."""
        ...


def validate(loop: Loop, harnesses: Collection[str], sources: Mapping[str, Source]) -> None:
    source = sources.get(loop.source)
    if source is None:
        raise RegistryError(f"unknown source {loop.source!r}")
    if loop.harness is not None and loop.harness not in harnesses:
        raise RegistryError(f"unknown harness {loop.harness!r}")
    if not loop.triggers:
        raise RegistryError("a loop needs at least one trigger")
    known = {"type", "id", *source.fields}
    for t in loop.triggers:
        for name, pattern in t.match.items():
            if name not in known:
                raise RegistryError(f"unknown event field {name!r}")
            try:
                re.compile(pattern)
            except re.error as e:
                raise RegistryError(f"bad regex for {name!r}: {e}") from e
        for label, template in (("dedup", t.dedup), ("concurrency", t.concurrency or "")):
            for _, name, spec, conversion in string.Formatter().parse(template):
                if name is not None and (name not in known or spec or conversion):
                    raise RegistryError(f"{label} may only name event fields, not {name!r}")


class Loops:
    """Starts a session for each event a loop's trigger matches, once per dedup key."""

    def __init__(self, registry: Registry, sources: Mapping[str, Source]):
        self.registry = registry
        self.sources = sources
        self._tasks: list[asyncio.Task] = []
        self._closing = False
        registry.session_env = self.session_env
        registry.on_turn_end = self._on_turn_end

    @property
    def store(self) -> Store:
        return self.registry.store

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(source.run(self.handle)) for source in self.sources.values()
        ]
        self._replay()

    async def aclose(self) -> None:
        self._closing = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def loops(self) -> list[ListedLoop]:
        seeded = self.store.seeded_loops()
        return [
            ListedLoop(**loop.model_dump(), seeded=loop.name in seeded)
            for loop in (Loop.model_validate_json(d) for d, _ in self.store.loops())
        ]

    def get(self, name: str) -> Loop | None:
        row = self.store.get_loop(name)
        return row and Loop.model_validate_json(row[0])

    def seed(self, loops: Collection[Loop]) -> None:
        """Makes the loops from the config exactly these; only the config changes them."""
        for loop in loops:
            validate(loop, self.registry.harnesses, self.sources)
        self.store.seed_loops({loop.name: loop.model_dump_json() for loop in loops})

    def save(self, loop: Loop) -> Loop:
        self.check_editable(loop.name)
        validate(loop, self.registry.harnesses, self.sources)
        self.store.put_loop(loop.name, loop.model_dump_json())
        return loop

    def delete(self, name: str) -> bool:
        self.check_editable(name)
        return self.store.delete_loop(name)

    def check_editable(self, name: str) -> None:
        if name in self.store.seeded_loops():
            raise Forbidden(f"loop {name!r} is set in the registry config")

    def handle(self, event: SourceEvent) -> list[Session]:
        started = []
        for definition, created_at in self.store.loops():
            loop = Loop.model_validate_json(definition)
            if not loop.enabled or loop.source != event.source or event.at < created_at:
                continue
            if (s := self._start(loop, event, created_at)) is not None:
                started.append(s)
        return started

    def _start(self, loop: Loop, event: SourceEvent, created_at: datetime) -> Session | None:
        """Starts a session for the event if a trigger matches and nothing blocks it.
        A blocked event is deferred rather than dropped: it runs when a turn ends,
        or at the next start, by then the block may be gone."""
        trigger = next((t for t in loop.triggers if _matches(t, event)), None)
        if trigger is None:
            return None
        fields = _Blank(event.fields)
        key = trigger.dedup.format_map(fields)
        if self.store.has_loop_run(loop.name, key, loop.rerun_when_archived):
            return None
        if loop.max_concurrent is not None and sum(
            map(self.registry.busy, self.store.loop_sessions(loop.name))
        ) >= loop.max_concurrent:
            self._defer(loop.name, event, key)
            return None
        concurrency = trigger.concurrency and trigger.concurrency.format_map(fields)
        if concurrency and any(
            map(self.registry.busy, self.store.loop_run_sessions(loop.name, concurrency))
        ):
            self._defer(loop.name, event, key)
            return None
        try:
            s = self.registry.create_session(
                ME,
                harness=loop.harness or self.registry.default_harness,
                origin="loop",
                model=loop.model,
                task=[TextPart(type="text", text=_task(loop, event))],
            )
        except RegistryError:
            log.exception("loop %s could not start a session", loop.name)
            return None
        self.store.insert_loop_run(loop.name, key, s.id, event.to_json(), concurrency)
        return s

    def _defer(self, loop: str, event: SourceEvent, key: str) -> None:
        self.store.insert_pending(loop, event.to_json())
        log.info(
            "loop %s defers event %s (key %s) while its sessions are busy",
            loop,
            event.fields.get("id"),
            key,
        )

    def _on_turn_end(self, session_id: str) -> None:
        """A session's turn is over, so whatever blocked on it may run now."""
        if not self._closing:
            self._replay()

    def _replay(self) -> None:
        """Runs the deferred events, oldest first. Each is taken out before its
        loop tries it again, so a still-blocked one is deferred anew, not kept twice."""
        for pending_id, name, raw in self.store.pending():
            self.store.delete_pending(pending_id)
            row = self.store.get_loop(name)
            if row is None:
                continue
            loop = Loop.model_validate_json(row[0])
            event = SourceEvent.from_json(raw)
            if loop.enabled and loop.source == event.source and event.at >= row[1]:
                self._start(loop, event, row[1])

    async def session_env(self, session: Session) -> Mapping[str, str]:
        raw = self.store.loop_run_event(session.id)
        if raw is None:
            return {}
        event = SourceEvent.from_json(raw)
        return await self.sources[event.source].session_env(event)


def _matches(trigger: Trigger, event: SourceEvent) -> bool:
    return trigger.event == event.type and all(
        re.search(pattern, event.fields.get(name, ""))
        for name, pattern in trigger.match.items()
    )


class _Blank(dict):
    """A field an event lacks is empty, e.g. head_sha on a comment."""

    def __missing__(self, key: str) -> str:
        return ""


def _task(loop: Loop, event: SourceEvent) -> str:
    fields = "\n".join(f"{k}: {v}" for k, v in event.fields.items())
    return f"{loop.prompt}\n\nEvent from {event.source}:\n{fields}"
