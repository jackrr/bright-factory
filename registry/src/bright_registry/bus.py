import asyncio
from collections.abc import AsyncIterator
from contextlib import contextmanager
from dataclasses import dataclass

from bright_protocol import Message, Session


@dataclass(frozen=True)
class MessageEvent:
    seq: int
    message: Message


@dataclass(frozen=True)
class SessionEvent:
    session: Session


BusEvent = MessageEvent | SessionEvent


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


async def _iterate(q: asyncio.Queue[BusEvent]) -> AsyncIterator[BusEvent]:
    while True:
        yield await q.get()
