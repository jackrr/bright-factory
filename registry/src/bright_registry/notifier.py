import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from dataclasses import dataclass

import httpx
from bright_protocol import SessionEvent

from bright_registry.harness import message_text
from bright_registry.registry import Registry

log = logging.getLogger(__name__)

TITLES = {"needs-me": "Needs you", "done": "Done", "failed": "Failed"}
MAX_MESSAGE = 500


@dataclass(frozen=True)
class Push:
    session_id: str
    """The conversation's top-level session."""
    attention: str
    title: str
    message: str


Send = Callable[[Push], Awaitable[None]]


class Notifier:
    """Pushes when a conversation's attention becomes needs-me, done or failed."""

    def __init__(self, registry: Registry, send: Send):
        self.registry = registry
        self.send = send
        self._attention: dict[str, str] = {}
        self._stack = ExitStack()
        self._task: asyncio.Task | None = None
        self._sending: set[asyncio.Task] = set()

    def start(self) -> None:
        for root in self.registry.store.roots():
            self._attention[root.id] = self.registry.attention(self.registry.tree(root.id))
        live = self._stack.enter_context(self.registry.bus.subscribe())
        self._task = asyncio.create_task(self._follow(live))

    async def aclose(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._stack.close()
        await asyncio.gather(*self._sending, return_exceptions=True)

    async def _follow(self, live) -> None:
        async for event in live:
            if isinstance(event, SessionEvent):
                try:
                    self._check(event.session.id)
                except Exception:
                    log.exception("attention check failed for session %s", event.session.id)

    def _check(self, session_id: str) -> None:
        """Reads the tree's state when the event is handled, not when it was
        published, so a parent woken by its child's close already counts as working."""
        root = self.registry.root(session_id)
        tree = self.registry.tree(root.id)
        attention = self.registry.attention(tree)
        before = self._attention.get(root.id)
        self._attention[root.id] = attention
        if before is None or before == attention or attention not in TITLES:
            return
        last = self.registry.store.last_message([s.id for s in tree], "agent")
        push = Push(
            session_id=root.id,
            attention=attention,
            title=TITLES[attention],
            message=_shorten(message_text(last) if last else TITLES[attention]),
        )
        task = asyncio.create_task(self._send(push))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    async def _send(self, push: Push) -> None:
        try:
            await self.send(push)
        except Exception:
            log.exception("push failed for session %s", push.session_id)


def _shorten(text: str) -> str:
    return text if len(text) <= MAX_MESSAGE else text[: MAX_MESSAGE - 1] + "…"


class Ntfy:
    """Publishes pushes to an ntfy topic. With web_url, a push opens the
    conversation in the browser client at <web_url>/sessions/<id>."""

    PRIORITY = {"needs-me": "high", "done": "default", "failed": "default"}
    TAGS = {"needs-me": "bell", "done": "white_check_mark", "failed": "x"}

    def __init__(self, url: str, token: str | None = None, web_url: str | None = None):
        self.url = url
        self.token = token
        self.web_url = web_url
        self.client = httpx.AsyncClient(timeout=10)

    async def __call__(self, push: Push) -> None:
        headers = {
            "Title": push.title,
            "Priority": self.PRIORITY[push.attention],
            "Tags": self.TAGS[push.attention],
        }
        if self.web_url:
            headers["Click"] = f"{self.web_url.rstrip('/')}/sessions/{push.session_id}"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        r = await self.client.post(self.url, content=push.message.encode(), headers=headers)
        r.raise_for_status()

    async def aclose(self) -> None:
        await self.client.aclose()
