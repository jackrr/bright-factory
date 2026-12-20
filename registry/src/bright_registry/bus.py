import asyncio
from collections.abc import AsyncIterator
from contextlib import contextmanager

from bright_protocol import (
    MessageEvent,
    ReadEvent,
    SessionEvent,
    TextDeltaEvent,
    ToolCallEvent,
)

BusEvent = MessageEvent | SessionEvent | TextDeltaEvent | ToolCallEvent | ReadEvent


class Bus:
    """In-process fan-out of transcript and session changes to live subscribers."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[BusEvent]] = set()

    def publish(self, event: BusEvent) -> None:
        for q in self._queues:
            q.put_nowait(event)

    @contextmanager
    def subscribe(self):
        q: asyncio.Queue[BusEvent] = asyncio.Queue()
        self._queues.add(q)
        try:
            yield _iterate(q)
        finally:
            self._queues.discard(q)


def describe(event: BusEvent) -> str:
    """One line for the log, to time an event from the agent to each stream."""
    match event:
        case ToolCallEvent():
            return f"tool-call {event.tool_call_id} {event.status or '-'}"
        case TextDeltaEvent():
            return f"text-delta {len(event.text)} chars"
        case MessageEvent():
            return f"message seq {event.seq} from {event.message.role}"
        case SessionEvent():
            return f"session {event.session.id} {event.session.status}"
        case _:
            return event.type


async def _iterate(q: asyncio.Queue[BusEvent]) -> AsyncIterator[BusEvent]:
    while True:
        yield await q.get()
