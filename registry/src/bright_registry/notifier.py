import asyncio
import html
import logging
import re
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
    """Pushes when a conversation's attention becomes needs-me or failed, or
    done for a conversation I started."""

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
        if attention == "done" and root.origin.root != "me":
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


_URL = re.compile(r"https?://[^\s<>\"']+")


def _linkify(text: str) -> str:
    """Wraps the bare http(s) URLs in HTML-escaped text in <a> tags. Telegram
    renders links only where the markup says so: under parse_mode HTML a bare
    URL stays plain text, so a URL in the agent's message — a pull request, a
    trace — would not be clickable. The text arrives escaped, and an escaped
    URL is a valid href value as it stands, so the match is reused verbatim.
    Trailing punctuation after a URL is not part of it."""

    def wrap(match: re.Match) -> str:
        url = match.group(0)
        tail = ""
        while url and url[-1] in ".,;:!?)]}'\"":
            tail = url[-1] + tail
            url = url[:-1]
        if not url:
            return match.group(0)
        return f'<a href="{url}">{url}</a>{tail}'

    return _URL.sub(wrap, text)


class Telegram:
    """Messages pushes to a Telegram chat. With web_url, a push links the
    conversation in the browser client at <web_url>/sessions/<id>."""

    def __init__(self, bot_token: str, chat_id: str, web_url: str | None = None):
        self.url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self.chat_id = chat_id
        self.web_url = web_url
        self.client = httpx.AsyncClient(timeout=10)

    async def __call__(self, push: Push) -> None:
        text = f"{html.escape(push.title)}\n{_linkify(html.escape(push.message))}"
        if self.web_url:
            url = html.escape(f"{self.web_url.rstrip('/')}/sessions/{push.session_id}", quote=True)
            text += f'\n<a href="{url}">{url}</a>'
        r = await self.client.post(
            self.url,
            json={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"},
        )
        r.raise_for_status()

    async def aclose(self) -> None:
        await self.client.aclose()
