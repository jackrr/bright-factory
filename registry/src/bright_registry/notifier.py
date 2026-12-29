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
SUMMARY_MAX = 300


@dataclass(frozen=True)
class Push:
    session_id: str
    """The conversation's top-level session."""
    attention: str
    title: str
    message: str
    """A concise summary of the agent's last message, empty when it has none."""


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
            message=_summary(message_text(last)) if last else "",
        )
        task = asyncio.create_task(self._send(push))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    async def _send(self, push: Push) -> None:
        try:
            await self.send(push)
        except Exception:
            log.exception("push failed for session %s", push.session_id)


_MD_LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)\s]+\)")
_FENCE_LINE = re.compile(r"^\s*(?:```|~~~)[^\n]*$", re.M)
_HEADING = re.compile(r"^\s*#{1,6}\s*", re.M)
_QUOTE = re.compile(r"^\s*>\s?", re.M)
_LIST_MARKER = re.compile(r"^(\s*)[-*+]\s+", re.M)
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def _summary(text: str) -> str:
    """The agent's message as a short note for a push: markdown stripped,
    whitespace collapsed, and cut at a sentence or word boundary under
    SUMMARY_MAX, so the notification reads as a line or two rather than the
    wall of text the agent wrote for the transcript. A cut lands before a
    partial word, so a URL straddling the limit is dropped, not broken."""

    def link(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        return url if label.strip() == url else f"{label} ({url})"

    text = _MD_IMAGE.sub(r"\1", text)
    text = _MD_LINK.sub(link, text)
    text = _FENCE_LINE.sub("", text)
    text = _HEADING.sub("", text)
    text = _QUOTE.sub("", text)
    text = _LIST_MARKER.sub(r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("~~", "").replace("`", "")
    text = re.sub(r"(?<!\w)\*(?=\S)(.+?)(?<=\S)\*(?!\w)", r"\1", text, flags=re.S)
    text = re.sub(r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)", r"\1", text, flags=re.S)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= SUMMARY_MAX:
        return text
    head = text[:SUMMARY_MAX]
    # Keep whole sentences while there is room; otherwise keep whole words.
    ends = [m.end() for m in _SENTENCE_END.finditer(head)]
    cut = ends[-1] if ends and ends[-1] >= 40 else head.rfind(" ")
    if cut <= 0:
        cut = SUMMARY_MAX
    return text[:cut].rstrip() + "…"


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
    """Messages pushes to a Telegram chat. With web_url, a push carries the
    conversation as an inline-keyboard button linking <web_url>/sessions/<id>
    in the browser client. Telegram renders those buttons natively, so the
    link is clickable whatever the message text does, and the body stays
    free of a bare URL line."""

    def __init__(self, bot_token: str, chat_id: str, web_url: str | None = None):
        self.url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self.chat_id = chat_id
        self.web_url = web_url
        self.client = httpx.AsyncClient(timeout=10)

    async def __call__(self, push: Push) -> None:
        text = f"<b>{html.escape(push.title)}</b>"
        if push.message:
            text += f"\n{_linkify(html.escape(push.message))}"
        payload: dict = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"}
        if self.web_url:
            payload["reply_markup"] = {
                "inline_keyboard": [
                    [
                        {
                            "text": "Open conversation",
                            "url": f"{self.web_url.rstrip('/')}/sessions/{push.session_id}",
                        }
                    ]
                ]
            }
        r = await self.client.post(self.url, json=payload)
        r.raise_for_status()

    async def aclose(self) -> None:
        await self.client.aclose()
