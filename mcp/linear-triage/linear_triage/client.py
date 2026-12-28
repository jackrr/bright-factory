import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

API_URL = "https://api.linear.app/graphql"
TOKEN_URL = "https://api.linear.app/oauth/token"
TOKEN_SCOPES = "read,write,app:assignable"
TOKEN_RENEW_BEFORE_SECONDS = 24 * 3600

ISSUE_FIELDS = """
  id
  identifier
  title
  url
  priority
  estimate
  dueDate
  createdAt
  description
  branchName
  state { name type }
  project { name }
  team { key }
  labels(first: 20) { nodes { id name parent { name } } }
"""

TEAM_QUERY = """
query Team($key: String!) {
  teams(first: 1, filter: { key: { eq: $key } }) {
    nodes {
      id
      key
      timezone
      labels(first: 50) { nodes { id name parent { name } } }
      projects(first: 50) { nodes { id name description status { type } } }
      states(first: 10) { nodes { id name type position } }
    }
  }
}
"""

OPEN_ISSUES_QUERY = f"""
query OpenIssues($key: String!, $after: String) {{
  issues(
    first: 100
    after: $after
    filter: {{
      team: {{ key: {{ eq: $key }} }}
      state: {{ type: {{ in: ["backlog", "unstarted", "started"] }} }}
    }}
  ) {{
    nodes {{ {ISSUE_FIELDS} }}
    pageInfo {{ hasNextPage endCursor }}
  }}
}}
"""

VIEWER_QUERY = """
query Viewer {
  viewer { id name }
}
"""

ISSUE_QUERY = f"""
query Issue($id: String!) {{
  issue(id: $id) {{ {ISSUE_FIELDS} }}
}}
"""

ISSUE_DETAIL_QUERY = f"""
query IssueDetail($id: String!) {{
  issue(id: $id) {{
    {ISSUE_FIELDS}
    parent {{ identifier title }}
    children(first: 50) {{ nodes {{ identifier title state {{ name }} }} }}
    comments(first: 50) {{ nodes {{ body createdAt user {{ name }} }} }}
  }}
}}
"""

CREATE_ISSUE_MUTATION = f"""
mutation CreateIssue($input: IssueCreateInput!) {{
  issueCreate(input: $input) {{
    success
    issue {{ {ISSUE_FIELDS} }}
  }}
}}
"""

UPDATE_ISSUE_MUTATION = f"""
mutation UpdateIssue($id: String!, $input: IssueUpdateInput!) {{
  issueUpdate(id: $id, input: $input) {{
    success
    issue {{ {ISSUE_FIELDS} }}
  }}
}}
"""


class LinearError(ToolError):
    """A Linear request failed; the message says why, for the agent to read."""


class LinearClient:
    """Talks to Linear as an OAuth app, with client-credentials tokens."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        http_client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._client_id = client_id
        self._client_secret = client_secret
        self._client = http_client or httpx.Client(timeout=15.0)
        self._clock = clock
        self._token: str | None = None
        self._token_expires = 0.0
        self._token_lock = threading.Lock()

    def _access_token(self, rejected: str | None = None) -> str:
        with self._token_lock:
            if self._token == rejected:
                self._token = None
            return self._fresh_token()

    def _fresh_token(self) -> str:
        if self._token and self._clock() < self._token_expires - TOKEN_RENEW_BEFORE_SECONDS:
            return self._token
        if not (self._client_id and self._client_secret):
            raise LinearError(
                "LINEAR_CLIENT_ID and LINEAR_CLIENT_SECRET are not set in the linear-triage "
                "server's environment"
            )
        try:
            response = self._client.post(
                TOKEN_URL,
                data={"grant_type": "client_credentials", "scope": TOKEN_SCOPES},
                auth=(self._client_id, self._client_secret),
            )
        except httpx.RequestError as e:
            raise LinearError(f"Linear is unreachable: {type(e).__name__}: {e}") from e
        if response.is_error:
            raise LinearError(
                f"Linear refused the OAuth app a token ({response.status_code}): {response.text[:200]}"
            )
        body = response.json()
        self._token = body["access_token"]
        self._token_expires = self._clock() + body.get("expires_in", 0)
        return self._token

    def _query(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        token = self._access_token()
        response = self._post_graphql(token, query, variables)
        if response.status_code == 401:
            response = self._post_graphql(self._access_token(rejected=token), query, variables)
        if response.status_code == 401:
            raise LinearError("Linear rejected the OAuth app's token (401)")
        try:
            body = response.json()
        except ValueError:
            body = {}
        if errors := body.get("errors"):
            if any("too complex" in e.get("message", "") for e in errors):
                raise LinearError(
                    "linear-triage bug: the query is over Linear's complexity limit. "
                    "Retrying won't help; tell the user."
                )
            raise LinearError("Linear: " + "; ".join(e.get("message", str(e)) for e in errors))
        if response.is_error or "data" not in body:
            raise LinearError(f"Linear answered {response.status_code}: {response.text[:200]}")
        return body["data"]

    def _post_graphql(self, token: str, query: str, variables: dict[str, Any]) -> httpx.Response:
        try:
            return self._client.post(
                API_URL,
                json={"query": query, "variables": variables},
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.RequestError as e:
            raise LinearError(f"Linear is unreachable: {type(e).__name__}: {e}") from e

    def team(self, key: str) -> dict[str, Any]:
        nodes = self._query(TEAM_QUERY, {"key": key})["teams"]["nodes"]
        if not nodes:
            raise LinearError(f"no Linear team with key {key}")
        return nodes[0]

    def open_issues(self, team_key: str) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        after = None
        while True:
            page = self._query(OPEN_ISSUES_QUERY, {"key": team_key, "after": after})["issues"]
            issues.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                return issues
            after = page["pageInfo"]["endCursor"]

    def create_issue(self, input: dict[str, Any]) -> dict[str, Any]:
        result = self._query(CREATE_ISSUE_MUTATION, {"input": input})["issueCreate"]
        if not result["success"]:
            raise LinearError("Linear did not create the issue")
        return result["issue"]

    def issue(self, identifier: str, detail: bool = False) -> dict[str, Any]:
        try:
            query = ISSUE_DETAIL_QUERY if detail else ISSUE_QUERY
            issue = self._query(query, {"id": identifier})["issue"]
        except LinearError as e:
            raise LinearError(f"no Linear issue {identifier}: {e}") from e
        if issue is None:
            raise LinearError(f"no Linear issue {identifier}")
        return issue

    def viewer(self) -> dict[str, Any]:
        viewer = self._query(VIEWER_QUERY, {}).get("viewer")
        if not viewer or not viewer.get("id"):
            raise LinearError("Linear returned no app user for the OAuth token")
        return viewer

    def update_issue(self, id: str, input: dict[str, Any]) -> dict[str, Any]:
        result = self._query(UPDATE_ISSUE_MUTATION, {"id": id, "input": input})["issueUpdate"]
        if not result["success"]:
            raise LinearError("Linear did not update the issue")
        return result["issue"]
