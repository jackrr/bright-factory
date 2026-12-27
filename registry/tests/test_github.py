import hashlib
import hmac
import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import jwt
import pytest
from conftest import TOKEN
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from bright_registry.github import GitHub, with_repo_tokens
from bright_registry.loops import Loop, Trigger
from bright_registry.main import create_app
from bright_registry.store import Store, now

pytestmark = pytest.mark.anyio

APP_ID = 42
SECRET = "hook-secret"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()

REVIEW = Loop(
    name="review",
    source="github",
    triggers=[
        Trigger(event="pull_request.opened", match={"draft": "^false$"}, dedup="{repo}#{number}"),
        Trigger(event="pull_request.ready_for_review", dedup="{repo}#{number}"),
        Trigger(event="issue_comment.created", match={"body": r"^/review\b"}),
    ],
    prompt="Review it.",
)


def ts(delta=timedelta()):
    return (now() + delta).isoformat().replace("+00:00", "Z")


def pr(number=7, draft=False, created=None):
    return {
        "number": number,
        "title": "Add things",
        "html_url": f"https://github.com/o/r/pull/{number}",
        "user": {"login": "alice"},
        "author_association": "OWNER",
        "draft": draft,
        "head": {"sha": "abc123"},
        "base": {"ref": "main"},
        "body": "Adds things.",
        "created_at": created or ts(timedelta(minutes=1)),
        "updated_at": ts(timedelta(minutes=2)),
    }


def comment(id=100, body="/review", number=7, app=None):
    return {
        "id": id,
        "body": body,
        "user": {"login": "bob"},
        "author_association": "COLLABORATOR",
        "created_at": ts(timedelta(minutes=1)),
        "issue_url": f"https://api.github.com/repos/o/r/issues/{number}",
        "performed_via_github_app": app,
    }


class FakeGitHub:
    """The GitHub API, as much of it as the source uses."""

    def __init__(self):
        self.pulls = [pr()]
        self.comments = [comment()]
        self.token_requests = []
        self.since = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers["Authorization"].removeprefix("Bearer ")
        if path.startswith("/app/"):
            claims = jwt.decode(auth, KEY.public_key(), algorithms=["RS256"])
            assert claims["iss"] == str(APP_ID)
        if path == "/app/installations":
            return httpx.Response(200, json=[{"id": 9}])
        if path == "/app/installations/9/access_tokens":
            body = json.loads(request.content or "{}")
            self.token_requests.append(body)
            return httpx.Response(
                201, json={"token": "inst-token", "expires_at": ts(timedelta(hours=1))}
            )
        if path == "/repos/o/r/installation":
            jwt.decode(auth, KEY.public_key(), algorithms=["RS256"])
            return httpx.Response(200, json={"id": 9})
        assert auth == "inst-token"
        if path == "/installation/repositories":
            if request.url.params.get("page") == "2":
                return httpx.Response(200, json={"repositories": [{"full_name": "o/s"}]})
            return httpx.Response(
                200,
                json={"repositories": [{"full_name": "o/r"}]},
                headers={"Link": '<https://api.github.com/installation/repositories?page=2>; rel="next"'},
            )
        if path == "/repos/o/r/pulls":
            return httpx.Response(200, json=self.pulls)
        if path == "/repos/o/r/issues/comments":
            self.since.append(request.url.params["since"])
            return httpx.Response(200, json=self.comments)
        if path in ("/repos/o/s/pulls", "/repos/o/s/issues/comments"):
            return httpx.Response(200, json=[])
        return httpx.Response(404)


@pytest.fixture
def api():
    return FakeGitHub()


@pytest.fixture
def github(api):
    return GitHub(
        APP_ID,
        PEM,
        Store(),
        webhook_secret=SECRET,
        transport=httpx.MockTransport(api),
    )


async def test_poll_emits_open_prs_and_their_comments(github, api):
    events = []
    await github.poll(events.append)

    assert [e.fields["id"] for e in events] == ["o/r#7:opened", "o/r:comment:100"]
    opened, commented = events
    assert opened.fields == {
        "type": "pull_request.opened",
        "id": "o/r#7:opened",
        "repo": "o/r",
        "installation": "9",
        "number": "7",
        "title": "Add things",
        "url": "https://github.com/o/r/pull/7",
        "author": "alice",
        "association": "OWNER",
        "draft": "false",
        "head_sha": "abc123",
        "base": "main",
        "body": "Adds things.",
    }
    assert commented.fields["body"] == "/review"
    assert commented.fields["author"] == "bob"


async def test_poll_reads_comments_since_the_last_poll(github, api):
    for _ in range(3):
        await github.poll(lambda e: None)
    first, second, third = api.since
    assert first == second < third


async def test_poll_skips_comments_on_closed_prs_and_its_own(github, api):
    api.comments = [comment(id=1, number=8), comment(id=2, app={"id": APP_ID})]
    events = []
    await github.poll(events.append)
    assert [e.type for e in events] == ["pull_request.opened"]


def webhook_payloads():
    return {
        "opened": ("pull_request", {"action": "opened", "pull_request": pr()}),
        "ready": ("pull_request", {"action": "ready_for_review", "pull_request": pr()}),
        "comment": (
            "issue_comment",
            {
                "action": "created",
                "issue": {**pr(), "pull_request": {}},
                "comment": comment(),
            },
        ),
        "issue comment": (
            "issue_comment",
            {"action": "created", "issue": pr(), "comment": comment()},
        ),
        "closed": ("pull_request", {"action": "closed", "pull_request": pr()}),
    }


@pytest.mark.parametrize(
    "case, type",
    [
        ("opened", "pull_request.opened"),
        ("ready", "pull_request.ready_for_review"),
        ("comment", "issue_comment.created"),
        ("issue comment", None),
        ("closed", None),
    ],
)
async def test_webhook_events(github, case, type):
    name, payload = webhook_payloads()[case]
    payload = {**payload, "repository": {"full_name": "o/r"}, "installation": {"id": 9}}
    events = github.events(name, payload)
    assert [e.type for e in events] == ([type] if type else [])


async def test_webhook_and_poll_give_an_event_the_same_id(github):
    polled = []
    await github.poll(polled.append)
    name, payload = webhook_payloads()["opened"]
    payload = {**payload, "repository": {"full_name": "o/r"}, "installation": {"id": 9}}
    assert github.events(name, payload)[0].fields["id"] == polled[0].fields["id"]


async def test_session_env_is_a_token_for_the_events_repo(github, api):
    polled = []
    await github.poll(polled.append)
    assert await github.session_env(polled[0]) == {"GH_TOKEN": "inst-token"}
    assert api.token_requests[-1] == {"repositories": ["r"]}


async def test_a_harness_repo_gives_its_sessions_a_token_for_it(github, api):
    async def loop_env(session):
        return {"GH_TOKEN": "loop-token"} if session.origin == "loop" else {}

    env = with_repo_tokens(loop_env, {"dev": (github, ["o/r", "o/s"])})

    dev = SimpleNamespace(harness="dev", origin="agent")
    assert await env(dev) == {"GH_TOKEN": "inst-token"}
    assert api.token_requests[-1] == {"repositories": ["r", "s"]}
    assert await env(SimpleNamespace(harness="other", origin="agent")) == {}
    assert await env(SimpleNamespace(harness="dev", origin="loop")) == {"GH_TOKEN": "loop-token"}


def signed(body: bytes, secret=SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_webhook_starts_a_loop_session_once(registry, github):
    with TestClient(
        create_app(registry, sources={"github": github}),
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        client.portal.call(client.app.state.loops.save, REVIEW)
        name, payload = webhook_payloads()["opened"]
        body = json.dumps(
            {**payload, "repository": {"full_name": "o/r"}, "installation": {"id": 9}}
        ).encode()

        def deliver(signature):
            return client.post(
                "/github/webhook",
                content=body,
                headers={"X-GitHub-Event": name, "X-Hub-Signature-256": signature},
            )

        assert deliver(signed(body, "wrong")).status_code == 401
        assert registry.store.roots() == []
        assert deliver(signed(body)).status_code == 204
        assert deliver(signed(body)).status_code == 204
        (s,) = registry.store.roots()
        assert s.origin.root == "loop"
