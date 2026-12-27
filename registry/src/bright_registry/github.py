import asyncio
import hashlib
import hmac
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import httpx
import jwt
from bright_protocol import Session
from fastapi import Request, Response

from bright_registry.loops import Emit, SourceEvent
from bright_registry.store import Store, now

log = logging.getLogger(__name__)

API_URL = "https://api.github.com"
NAME = "github"
WEBHOOK_PATH = "/github/webhook"

COMMON_FIELDS = ("repo", "installation", "number", "title", "url", "author", "association", "body")
"""author and association (GitHub's author_association, e.g. OWNER or COLLABORATOR) are
of whoever opened the pull request or wrote the comment; body is that text."""
PR_FIELDS = (*COMMON_FIELDS, "draft", "head_sha", "base")
COMMENT_FIELDS = (*COMMON_FIELDS, "comment_id")


class GitHub:
    """A GitHub App as a loop source. Hears of pull requests opened or marked ready for
    review, and of comments on open pull requests, from webhooks and by polling the
    repositories the App is installed on. Polling backs up missed webhook deliveries;
    both give an event the same id."""

    fields = tuple(dict.fromkeys(PR_FIELDS + COMMENT_FIELDS))

    def __init__(
        self,
        app_id: int,
        private_key: str,
        store: Store,
        webhook_secret: str | None = None,
        poll_interval: float = 300,
        api_url: str = API_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.app_id = app_id
        self.private_key = private_key
        self.store = store
        self.webhook_secret = webhook_secret
        self.poll_interval = poll_interval
        self.http = httpx.AsyncClient(
            base_url=api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
            transport=transport,
        )
        self._emit: Emit | None = None
        self._tokens: dict[str, tuple[str, datetime]] = {}

    async def aclose(self) -> None:
        await self.http.aclose()

    async def run(self, emit: Emit) -> None:
        self._emit = emit
        while True:
            try:
                await self.poll(emit)
            except Exception:
                log.exception("polling GitHub failed")
            await asyncio.sleep(self.poll_interval)

    async def poll(self, emit: Emit) -> None:
        started = now()
        since = self.store.cursor(NAME) or started.isoformat()
        for inst in await self._all("/app/installations", self._jwt()):
            installation = str(inst["id"])
            token = await self._installation_token(installation)
            for repo in await self._all("/installation/repositories", token, "repositories"):
                full = repo["full_name"]
                pulls = await self._all(f"/repos/{full}/pulls", token, params={"state": "open"})
                for pr in pulls:
                    emit(_pr_event("pull_request.opened", full, installation, pr))
                prs = {pr["number"]: pr for pr in pulls}
                comments = await self._all(
                    f"/repos/{full}/issues/comments", token, params={"since": since}
                )
                for c in comments:
                    pr = prs.get(int(c["issue_url"].rsplit("/", 1)[1]))
                    if pr and not self._own(c):
                        emit(_comment_event(full, installation, pr, c))
        self.store.set_cursor(NAME, started.isoformat())

    def events(self, name: str, payload: Mapping[str, Any]) -> list[SourceEvent]:
        """The events in a webhook delivery."""
        action = payload.get("action")
        repo = (payload.get("repository") or {}).get("full_name")
        installation = str((payload.get("installation") or {}).get("id", ""))
        if name == "pull_request" and action in ("opened", "ready_for_review"):
            return [_pr_event(f"pull_request.{action}", repo, installation, payload["pull_request"])]
        if (
            name == "issue_comment"
            and action == "created"
            and "pull_request" in payload["issue"]
            and not self._own(payload["comment"])
        ):
            return [_comment_event(repo, installation, payload["issue"], payload["comment"])]
        return []

    def verify(self, body: bytes, signature: str | None) -> bool:
        if not self.webhook_secret or not signature:
            return False
        expected = hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(f"sha256={expected}", signature)

    async def session_env(self, event: SourceEvent) -> Mapping[str, str]:
        return await self.repo_env(event.fields["repo"], event.fields["installation"])

    async def repo_env(
        self, repos: str | Sequence[str], installation: str | None = None
    ) -> Mapping[str, str]:
        """GH_TOKEN for the App, limited to repos ("owner/name"), for an hour."""
        repos = [repos] if isinstance(repos, str) else list(repos)
        jwt_auth = _auth(self._jwt())
        if installation is None:
            r = await self.http.get(f"/repos/{repos[0]}/installation", headers=jwt_auth)
            r.raise_for_status()
            installation = str(r.json()["id"])
        r = await self.http.post(
            f"/app/installations/{installation}/access_tokens",
            headers=jwt_auth,
            json={"repositories": [repo.split("/", 1)[1] for repo in repos]},
        )
        r.raise_for_status()
        return {"GH_TOKEN": r.json()["token"]}

    def _own(self, comment: Mapping[str, Any]) -> bool:
        app = comment.get("performed_via_github_app") or {}
        return app.get("id") == self.app_id

    def _jwt(self) -> str:
        issued = int(time.time()) - 60
        return jwt.encode(
            {"iat": issued, "exp": issued + 540, "iss": str(self.app_id)},
            self.private_key,
            algorithm="RS256",
        )

    async def _installation_token(self, installation: str) -> str:
        cached = self._tokens.get(installation)
        if cached and cached[1] - now() > timedelta(minutes=5):
            return cached[0]
        r = await self.http.post(
            f"/app/installations/{installation}/access_tokens", headers=_auth(self._jwt())
        )
        r.raise_for_status()
        body = r.json()
        self._tokens[installation] = (body["token"], datetime.fromisoformat(body["expires_at"]))
        return body["token"]

    async def _all(
        self, path: str, token: str, key: str | None = None, params: dict | None = None
    ) -> list[dict]:
        """Every page of a list; key names the list when the page is an object."""
        items: list[dict] = []
        url: str | None = path
        params = {"per_page": 100, **(params or {})}
        while url:
            r = await self.http.get(url, headers=_auth(token), params=params)
            r.raise_for_status()
            page = r.json()
            items += page[key] if key else page
            url, params = r.links.get("next", {}).get("url"), None
        return items


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _at(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp)


def _pr_event(type: str, repo: str, installation: str, pr: Mapping[str, Any]) -> SourceEvent:
    n = pr["number"]
    event_id = f"{repo}#{n}:{type.split('.')[1]}"
    at = pr["created_at"]
    if type == "pull_request.ready_for_review":
        event_id += f":{pr['updated_at']}"
        at = pr["updated_at"]
    return SourceEvent(
        NAME,
        _at(at),
        {
            "type": type,
            "id": event_id,
            "repo": repo,
            "installation": installation,
            "number": str(n),
            "title": pr["title"],
            "url": pr["html_url"],
            "author": pr["user"]["login"],
            "association": pr.get("author_association", ""),
            "draft": str(bool(pr.get("draft"))).lower(),
            "head_sha": pr["head"]["sha"],
            "base": pr["base"]["ref"],
            "body": pr.get("body") or "",
        },
    )


def _comment_event(
    repo: str, installation: str, pr: Mapping[str, Any], comment: Mapping[str, Any]
) -> SourceEvent:
    """pr is the pull request, or its issue as a webhook gives it."""
    return SourceEvent(
        NAME,
        _at(comment["created_at"]),
        {
            "type": "issue_comment.created",
            "id": f"{repo}:comment:{comment['id']}",
            "repo": repo,
            "installation": installation,
            "number": str(pr["number"]),
            "title": pr["title"],
            "url": pr["html_url"],
            "author": comment["user"]["login"],
            "association": comment.get("author_association", ""),
            "body": comment.get("body") or "",
            "comment_id": str(comment["id"]),
        },
    )


async def webhook(request: Request) -> Response:
    github: GitHub | None = getattr(request.app.state, "github", None)
    if github is None or github._emit is None:
        return Response(status_code=404)
    body = await request.body()
    if not github.verify(body, request.headers.get("X-Hub-Signature-256")):
        return Response(status_code=401)
    name = request.headers.get("X-GitHub-Event", "")
    for event in github.events(name, await request.json()):
        github._emit(event)
    return Response(status_code=204)


SessionEnv = Callable[[Session], Awaitable[Mapping[str, str]]]


def with_repo_tokens(env: SessionEnv, repos: Mapping[str, tuple[GitHub, Sequence[str]]]) -> SessionEnv:
    """env, plus GH_TOKEN from the App for the repositories its harness names in repos,
    unless env already has one, e.g. a loop's for its event."""

    async def session_env(session: Session) -> Mapping[str, str]:
        base = await env(session)
        if session.harness not in repos or "GH_TOKEN" in base:
            return base
        github, names = repos[session.harness]
        return {**base, **await github.repo_env(names)}

    return session_env
