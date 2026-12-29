import asyncio
import json

import httpx
import pytest
from test_registry import FakeHarness, text

from bright_registry import config
from bright_registry.notifier import SUMMARY_MAX, Notifier, Telegram, Push, _summary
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


async def test_push_summarizes_a_dense_agent_message(registry, harness, pushes):
    dense = (
        "**Done.** Opened [the PR](https://github.com/jackrr/bright-factory/pull/62).\n\n"
        + "It changes the notifier so that pushes are short. " * 10
    )

    async def work(turn):
        turn.emit([text(dense)])

    s = registry.create_session(ME, harness="fake")
    harness.behavior[s.id] = work
    registry.send(ME, s.id, [text("go")])
    await settle(registry)
    assert len(pushes) == 1
    (push,) = pushes
    assert push.attention == "done"
    assert push.message.startswith(
        "Done. Opened the PR (https://github.com/jackrr/bright-factory/pull/62)."
    )
    assert push.message.endswith("…")
    assert len(push.message) <= SUMMARY_MAX + 1
    assert "**" not in push.message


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


async def test_telegram_offers_the_conversation_as_a_button():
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
    # The conversation link is an inline-keyboard button: Telegram renders it
    # natively, so it is clickable whatever the message text does, and the
    # body carries no bare URL line of its own.
    assert json.loads(r.content) == {
        "chat_id": "42",
        "text": "<b>Needs you</b>\nok to buy?",
        "parse_mode": "HTML",
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Open conversation", "url": "https://bright.example/sessions/s1"}]
            ]
        },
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
        "<b>Failed</b>\na &lt; b &amp; c &gt; d"
    )
    assert json.loads(r.content)["reply_markup"]["inline_keyboard"][0][0]["url"] == (
        "https://bright.example/sessions/s1"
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
    # message gets its own <a> tag; the trailing period is not part of the
    # link, and the escaped & in the query stays as it is in both the href
    # and the text. The conversation link is the button, not a text line.
    assert json.loads(r.content)["text"] == (
        "<b>Done</b>\n"
        'PR opened: <a href="https://github.com/jackrr/bright-factory/pull/41">'
        "https://github.com/jackrr/bright-factory/pull/41</a>."
        ' Trace at <a href="https://phoenix.example/traces?a=1&amp;b=2">'
        "https://phoenix.example/traces?a=1&amp;b=2</a>"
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
    assert json.loads(r.content) == {
        "chat_id": "42",
        "text": "<b>Done</b>\nok",
        "parse_mode": "HTML",
    }


def test_summary_strips_markdown_and_leaves_a_short_message_alone():
    assert _summary("Done. The PR is open.") == "Done. The PR is open."
    assert (
        _summary("**Done.** Opened [the PR](https://x.dev/p).\n\n- opened it\n- merged it")
        == "Done. Opened the PR (https://x.dev/p). opened it merged it"
    )


def test_summary_cuts_a_long_message_at_a_word_boundary():
    summary = _summary("Short first sentence. " + "tail " * 100)
    assert summary.startswith("Short first sentence.")
    assert summary.endswith("…")
    assert len(summary) <= SUMMARY_MAX + 1
    assert not summary[:-1].endswith("tai")


def test_summary_cuts_a_long_message_at_a_sentence_boundary():
    summary = _summary("First sentence here. " + "More detail. " * 60)
    assert summary.endswith("…")
    assert len(summary) <= SUMMARY_MAX + 1
    assert summary.count(".") >= 2


def test_summary_drops_a_url_the_cut_would_break():
    summary = _summary("x" * 50 + " https://example.dev/" + "y" * 400)
    assert summary == "x" * 50 + "…"


def test_telegram_config(tmp_path):
    cfg = tmp_path / "registry.toml"
    cfg.write_text('web_url = "https://bright.example"\n[telegram]\nchat_id = "42"\n')
    (tmp_path / "telegram-bot-token").write_text("secret\n")

    c = config.load({"BRIGHT_REGISTRY_CONFIG": str(cfg), "CREDENTIALS_DIRECTORY": str(tmp_path)})
    assert c.telegram == config.TelegramConfig(chat_id="42", bot_token="secret")
    assert c.web_url == "https://bright.example"
    assert config.load({"BRIGHT_REGISTRY_CONFIG": str(cfg)}).telegram.bot_token is None
    assert config.load({}).telegram is None
