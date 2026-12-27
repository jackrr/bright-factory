import asyncio
import logging
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import httpx

from bright_registry.loops import Emit, SourceEvent
from bright_registry.store import now

log = logging.getLogger(__name__)

NAME = "linear"
API_URL = "https://api.linear.app/graphql"
TOKEN_URL = "https://api.linear.app/oauth/token"
TOKEN_SCOPES = "read,write,app:assignable"
TOKEN_RENEW_BEFORE_SECONDS = 24 * 3600
EVENT = "issue.eligible"

FIELDS = (
    "identifier",
    "title",
    "url",
    "description",
    "state",
    "labels",
    "project",
    "priority",
    "estimate",
    "due_date",
    "created_at",
    "updated_at",
    "branch_name",
)

PRIORITIES = {0: "", 1: "urgent", 2: "high", 3: "medium", 4: "low"}

_ELIGIBLE_QUERY = """
query EligibleIssues(
{team_variable}  $state: String!
  $label: String!
  $after: String
) {{
  issues(
    first: 50
    after: $after
    filter: {{
{team_filter}      state: {{ name: {{ eqIgnoreCase: $state }} }}
      labels: {{ some: {{ name: {{ eqIgnoreCase: $label }} }} }}
      hasBlockedByRelations: {{ eq: false }}
    }}
  ) {{
    nodes {{
      id
      identifier
      title
      url
      description
      priority
      estimate
      dueDate
      createdAt
      updatedAt
      branchName
      state {{ name }}
      project {{ name }}
      labels(first: 50) {{ nodes {{ name }} }}
    }}
    pageInfo {{ hasNextPage endCursor }}
  }}
}}"""

#: One team's eligible issues.
ELIGIBLE_QUERY = _ELIGIBLE_QUERY.format(
    team_variable="  $team: String!\n",
    team_filter="      team: { key: { eq: $team } }\n",
)
#: Every team's eligible issues in the org, whatever their projects: the project is
#: never a filter criterion.
ORG_ELIGIBLE_QUERY = _ELIGIBLE_QUERY.format(team_variable="", team_filter="")


class LinearError(Exception):
    pass


class Linear:
    """A Linear OAuth app as a loop source. Polls for unblocked issues in the configured
    status and label, in the configured team or, without one, in every team of the org
    whatever their projects, and emits an issue.eligible event for each."""

    fields = FIELDS

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        team_key: str | None = None,
        label: str = "agent-eligible",
        status: str = "Todo",
        poll_interval: float = 300,
        api_url: str = API_URL,
        token_url: str = TOKEN_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.client_id = client_id
        self.client_secret = client_secret
        self.team_key = team_key
        self.label = label
        self.status = status
        self.poll_interval = poll_interval
        self.api_url = api_url
        self.token_url = token_url
        self.http = httpx.AsyncClient(timeout=30, transport=transport)
        self._clock = time.monotonic
        self._token: str | None = None
        self._token_expires = 0.0

    async def aclose(self) -> None:
        await self.http.aclose()

    async def run(self, emit: Emit) -> None:
        while True:
            try:
                await self.poll(emit)
            except Exception:
                log.exception("polling Linear failed")
            await asyncio.sleep(self.poll_interval)

    async def poll(self, emit: Emit) -> None:
        at = now()
        for issue in await self._eligible():
            emit(_event(issue, at))

    async def session_env(self, event: SourceEvent) -> Mapping[str, str]:
        return {}

    async def _eligible(self) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        after = None
        while True:
            variables: dict[str, Any] = {
                "state": self.status,
                "label": self.label,
                "after": after,
            }
            if self.team_key:
                data = await self._query(
                    ELIGIBLE_QUERY, {"team": self.team_key, **variables}
                )
            else:
                data = await self._query(ORG_ELIGIBLE_QUERY, variables)
            page = data["issues"]
            issues.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
        return sorted(issues, key=lambda i: _issue_number(i["identifier"]))

    async def _query(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        token = await self._access_token()
        response = await self._post_graphql(token, query, variables)
        if response.status_code == 401:
            response = await self._post_graphql(
                await self._access_token(rejected=token), query, variables
            )
        if response.status_code == 401:
            raise LinearError("Linear rejected the OAuth app's token (401)")
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if errors := body.get("errors"):
            raise LinearError(
                "Linear: " + "; ".join(e.get("message", str(e)) for e in errors)
            )
        if response.is_error or "data" not in body:
            raise LinearError(
                f"Linear answered {response.status_code}: {response.text[:200]}"
            )
        return body["data"]

    async def _post_graphql(
        self, token: str, query: str, variables: dict[str, Any]
    ) -> httpx.Response:
        try:
            return await self.http.post(
                self.api_url,
                json={"query": query, "variables": variables},
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.RequestError as e:
            raise LinearError(f"Linear is unreachable: {type(e).__name__}: {e}") from e

    async def _access_token(self, rejected: str | None = None) -> str:
        if rejected is not None and self._token == rejected:
            self._token = None
        if self._token and self._clock() < self._token_expires - TOKEN_RENEW_BEFORE_SECONDS:
            return self._token
        try:
            response = await self.http.post(
                self.token_url,
                data={"grant_type": "client_credentials", "scope": TOKEN_SCOPES},
                auth=(self.client_id, self.client_secret),
            )
        except httpx.RequestError as e:
            raise LinearError(f"Linear is unreachable: {type(e).__name__}: {e}") from e
        if response.is_error:
            raise LinearError(
                f"Linear refused the OAuth app a token ({response.status_code}): "
                f"{response.text[:200]}"
            )
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict) or not isinstance(body.get("access_token"), str):
            raise LinearError(
                f"Linear's OAuth token response has no access_token: {response.text[:200]}"
            )
        self._token = body["access_token"]
        self._token_expires = self._clock() + body.get("expires_in", 0)
        return self._token


def _issue_number(identifier: str) -> int:
    try:
        return int(identifier.rsplit("-", 1)[-1])
    except ValueError:
        return 0


def _event(issue: Mapping[str, Any], at: datetime) -> SourceEvent:
    labels = issue.get("labels", {}).get("nodes", [])
    return SourceEvent(
        NAME,
        at,
        {
            "type": EVENT,
            "id": issue["identifier"],
            "identifier": issue["identifier"],
            "title": issue["title"],
            "url": issue["url"],
            "description": issue.get("description") or "",
            "state": (issue.get("state") or {}).get("name", ""),
            "labels": ", ".join(label["name"] for label in labels),
            "project": (issue.get("project") or {}).get("name", ""),
            "priority": PRIORITIES.get(issue.get("priority") or 0, ""),
            "estimate": ""
            if issue.get("estimate") is None
            else str(issue["estimate"]),
            "due_date": issue.get("dueDate") or "",
            "created_at": issue.get("createdAt", ""),
            "updated_at": issue.get("updatedAt", ""),
            "branch_name": issue.get("branchName") or "",
        },
    )
