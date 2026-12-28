import asyncio
import json

import httpx
import pytest
from test_registry import FakeHarness, text

from bright_registry import config
from bright_registry.notifier import Notifier, Telegram, Push
from bright_registry.registry import ME, Registry
from bright_registry.store import Store

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def harness():
    return FakeHarness()


@pytest.fixture
def registry(harness):
    return Registry(Store(), {"fake": harness})


@pytest.fixture
async def pushes(registry):
    sent: list[Push] = []

    async def send(push):
        sent.append(push)

    notifier = Notifier(registry, send)
    notifier.start()
    yield sent
    await notifier.aclose()


async def settle(registry):
    await registry.idle()
    for _ in range(5):
        await asyncio.sleep(0)


async def test_pushes_when_a_turn_finishes(registry, pushes):
    s = registry.create_session(ME, harness="fake", task=[text("hi")])
    await settle(registry)
    assert pushes == [Push(session_id=s.id, attention="done", title="Done", message="ok")]


async def test_no_push_for_a_conversation_that_never_ran(registry, pushes):
    registry.create_session(ME, harness="fake")
    await settle(registry)
    assert pushes == []


async def test_pushes_needs_me_then_done(registry, harness, pushes):
    async def asks(turn):
        await turn.request_approval("rm -rf build", None)
        turn.emit([text("cleaned")])

    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")
    harness.behavior[child.id] = asks
    registry.send(ME, child.id, [text("clean up")])
    for _ in range(5):
        await asyncio.sleep(0)

    assert [(p.session_id, p.attention) for p in pushes] == [(top.id, "needs-me")]
    assert pushes[0].message.endswith("rm -rf build: requested")
    approval_id = next(iter(registry._approvals))
    registry.decide(child.id, approval_id, "approved")
    await settle(registry)
    assert [(p.attention, p.message) for p in pushes[1:]] == [("done", "cleaned")]


async def test_child_finishing_waits_for_the_parent(registry, harness, pushes):
    gate = asyncio.Event()

    async def child_work(turn):
        await gate.wait()
        turn.emit([text("child done")])
        registry.close(turn.session.id, turn.session.id)

    top = registry.create_session(ME, harness="fake")
    child = registry.create_session(top.id, harness="fake")
    harness.behavior[child.id] = child_work
    registry.send(top.id, child.id, [text("go")])
    await asyncio.sleep(0)
    gate.set()
    await settle(registry)

    assert [(p.attention, p.message) for p in pushes] == [("done", "ok")]
    assert harness.prompts(top.id) == [[f"Session {child.id} is now done."]]


async def test_pushes_failed(registry, harness, pushes):
    async def crash(turn):
        raise RuntimeError("boom")

    s = registry.create_session(ME, harness="fake")
    harness.behavior[s.id] = crash
    registry.send(ME, s.id, [text("go")])
    await settle(registry)
    assert [p.attention for p in pushes] == ["failed"]


async def test_done_pushes_only_for_sessions_i_started(registry, pushes):
    mine = registry.create_session(ME, harness="fake", task=[text("hi")])
    registry.create_session(ME, harness="fake", task=[text("hi")], origin="loop")
    await settle(registry)
    assert [p.session_id for p in pushes] == [mine.id]


async def test_loop_sessions_still_push_needs_me_but_not_done(registry, harness, pushes):
    async def asks(turn):
        await turn.request_approval("rm -rf build", None)

    loop = registry.create_session(ME, harness="fake", origin="loop")
    harness.behavior[loop.id] = asks
    registry.send(ME, loop.id, [text("go")])
    for _ in range(5):
        await asyncio.sleep(0)
    assert [p.attention for p in pushes] == ["needs-me"]
    registry.decide(loop.id, next(iter(registry._approvals)), "approved")
    await settle(registry)
    assert [p.attention for p in pushes] == ["needs-me"]


async def test_telegram_deep_links_to_the_conversation():
    requests: list[httpx.Request] = []
    telegram = Telegram("tok", "42", "https://bright.example/")
    telegram.client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: requests.append(r) or httpx.Response(200))
    )
    await telegram(
        Push(session_id="s1", attention="needs-me", title="Needs you", message="ok to buy?")
    )
    await telegram.aclose()

    [r] = requests
    assert str(r.url) == "https://api.telegram.org/bottok/sendMessage"
    assert json.loads(r.content) == {
        "chat_id": "42",
        "text": 'Needs you\nok to buy?\n<a href="https://bright.example/sessions/s1">https://bright.example/sessions/s1</a>',
        "parse_mode": "HTML",
    }


async def test_telegram_escapes_the_message_so_markup_cannot_break_parsing():
    requests: list[httpx.Request] = []
    telegram = Telegram("tok", "42", "https://bright.example")
    telegram.client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: requests.append(r) or httpx.Response(200))
    )
    await telegram(
        Push(session_id="s1", attention="failed", title="Failed", message="a < b & c > d")
    )
    await telegram.aclose()

    [r] = requests
    assert json.loads(r.content)["text"] == (
        "Failed\na &lt; b &amp; c &gt; d\n"
        '<a href="https://bright.example/sessions/s1">https://bright.example/sessions/s1</a>'
    )


async def test_telegram_linkifies_urls_in_the_message_so_they_are_clickable():
    requests: list[httpx.Request] = []
    telegram = Telegram("tok", "42", "https://bright.example")
    telegram.client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: requests.append(r) or httpx.Response(200))
    )
    await telegram(
        Push(
            session_id="s1",
            attention="done",
            title="Done",
            message="PR opened: https://github.com/jackrr/bright-factory/pull/41. Trace at https://phoenix.example/traces?a=1&b=2",
        )
    )
    await telegram.aclose()

    [r] = requests
    # A bare URL stays plain text under parse_mode HTML, so each one in the
    # message gets its own <a> tag; the trailing period is not part of the link,
    # and the escaped & in the query stays as it is in both the href and the text.
    assert json.loads(r.content)["text"] == (
        "Done\n"
        'PR opened: <a href="https://github.com/jackrr/bright-factory/pull/41">'
        "https://github.com/jackrr/bright-factory/pull/41</a>."
        ' Trace at <a href="https://phoenix.example/traces?a=1&amp;b=2">'
        "https://phoenix.example/traces?a=1&amp;b=2</a>\n"
        '<a href="https://bright.example/sessions/s1">https://bright.example/sessions/s1</a>'
    )
    assert json.loads(r.content)["parse_mode"] == "HTML"


async def test_telegram_without_a_web_url_omits_the_link():
    requests: list[httpx.Request] = []
    telegram = Telegram("tok", "42")
    telegram.client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: requests.append(r) or httpx.Response(200))
    )
    await telegram(Push(session_id="s1", attention="done", title="Done", message="ok"))
    await telegram.aclose()

    [r] = requests
    assert json.loads(r.content) == {"chat_id": "42", "text": "Done\nok", "parse_mode": "HTML"}


def test_telegram_config(tmp_path):
    cfg = tmp_path / "registry.toml"
    cfg.write_text('web_url = "https://bright.example"\n[telegram]\nchat_id = "42"\n')
    (tmp_path / "telegram-bot-token").write_text("secret\n")

    c = config.load({"BRIGHT_REGISTRY_CONFIG": str(cfg), "CREDENTIALS_DIRECTORY": str(tmp_path)})
    assert c.telegram == config.TelegramConfig(chat_id="42", bot_token="secret")
    assert c.web_url == "https://bright.example"
    assert config.load({"BRIGHT_REGISTRY_CONFIG": str(cfg)}).telegram.bot_token is None
    assert config.load({}).telegram is None
