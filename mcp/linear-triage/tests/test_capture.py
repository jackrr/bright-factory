import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from linear_triage.client import LinearClient, LinearError
from linear_triage.todos import capture, capture_for_agent, complete, start, update

TEAM = {
    "id": "team-1",
    "key": "JAC",
    "timezone": "America/New_York",
    "labels": {
        "nodes": [
            {"id": "label-context", "name": "Context", "parent": None},
            {"id": "label-home", "name": "home", "parent": {"name": "Context"}},
            {"id": "label-out", "name": "out", "parent": {"name": "Context"}},
            {"id": "label-feature", "name": "Feature", "parent": None},
        ]
    },
    "projects": {
        "nodes": [
            {"id": "project-errands", "name": "Errands", "description": "", "status": {"type": "backlog"}},
            {"id": "project-home", "name": "Home", "description": "", "status": {"type": "backlog"}},
        ]
    },
    "states": {
        "nodes": [
            {"id": "state-backlog", "name": "Backlog", "type": "backlog", "position": 0},
            {"id": "state-todo", "name": "Todo", "type": "unstarted", "position": 1},
            {"id": "state-progress", "name": "In Progress", "type": "started", "position": 2},
            {"id": "state-merged", "name": "Merged", "type": "completed", "position": 9},
            {"id": "state-done", "name": "Done", "type": "completed", "position": 3},
            {"id": "state-canceled", "name": "Canceled", "type": "canceled", "position": 4},
        ]
    },
}


def issue(identifier: str, **fields) -> dict:
    return {
        "identifier": identifier,
        "title": "Buy stamps",
        "url": f"https://linear.app/x/issue/{identifier}",
        "priority": 0,
        "estimate": None,
        "dueDate": None,
        "createdAt": "2026-12-19T12:00:00.000Z",
        "branchName": f"{identifier.lower()}-buy-stamps",
        "state": {"name": "Backlog", "type": "backlog"},
        "project": None,
        "labels": {"nodes": []},
        **fields,
    }


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeLinear:
    """Linear's token endpoint and GraphQL API. Tokens are token-1, token-2, ...;
    revoked ones get a 401."""

    def __init__(self, handler):
        self.handler = handler
        self.tokens_issued = 0
        self.revoked: set[str] = set()
        self.requests: list[dict] = []
        self.clock = Clock()

    def client(self) -> LinearClient:
        http_client = httpx.Client(transport=httpx.MockTransport(self._handle))
        return LinearClient("client-id", "client-secret", http_client=http_client, clock=self.clock)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            assert request.headers["Authorization"] == httpx.BasicAuth(
                "client-id", "client-secret"
            )._auth_header
            assert dict(httpx.QueryParams(request.content.decode())) == {
                "grant_type": "client_credentials",
                "scope": "read,write,app:assignable",
            }
            self.tokens_issued += 1
            return httpx.Response(
                200,
                json={
                    "access_token": f"token-{self.tokens_issued}",
                    "token_type": "Bearer",
                    "expires_in": 2591999,
                    "scope": "read write",
                },
            )
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token in self.revoked:
            return httpx.Response(401, json={"errors": [{"message": "Authentication required"}]})
        body = json.loads(request.content)
        self.requests.append(body)
        return httpx.Response(200, json=self.handler(body))


def linear(handler) -> tuple[LinearClient, list[dict]]:
    fake = FakeLinear(handler)
    return fake.client(), fake.requests


def test_capture_resolves_project_contexts_and_size():
    def handler(body):
        assert "issueCreate" in body["query"]
        return {
            "data": {
                "issueCreate": {
                    "success": True,
                    "issue": issue(
                        "JAC-200",
                        estimate=2,
                        priority=2,
                        dueDate="2026-12-23",
                        project={"name": "Errands"},
                        labels={"nodes": [{"name": "out", "parent": {"name": "Context"}}]},
                    ),
                }
            }
        }

    client, requests = linear(handler)

    todo = capture(
        client,
        TEAM,
        "Buy stamps",
        project="errands",
        contexts=["out"],
        size="S",
        priority="high",
        due_date="2026-12-23",
    )

    assert requests[0]["variables"]["input"] == {
        "teamId": "team-1",
        "title": "Buy stamps",
        "projectId": "project-errands",
        "labelIds": ["label-out"],
        "estimate": 2,
        "priority": 2,
        "dueDate": "2026-12-23",
    }
    assert todo.identifier == "JAC-200"
    assert todo.contexts == ["out"]
    assert todo.size == "S"


def test_capture_unknown_project_lists_open_ones():
    client, requests = linear(lambda body: pytest.fail("no request expected"))

    with pytest.raises(LinearError, match="open projects: Errands, Home"):
        capture(client, TEAM, "Buy stamps", project="Garden")


AGENT_TEAM = {
    **TEAM,
    "labels": {
        "nodes": [
            *TEAM["labels"]["nodes"],
            {"id": "label-agent-eligible", "name": "agent-eligible", "parent": None},
        ]
    },
    "projects": {
        "nodes": [
            *TEAM["projects"]["nodes"],
            {
                "id": "project-bright-factory",
                "name": "Bright Factory",
                "description": "",
                "status": {"type": "backlog"},
            },
        ]
    },
}


def test_capture_for_agent_sets_project_label_and_status():
    def handler(body):
        assert "issueCreate" in body["query"]
        return {
            "data": {
                "issueCreate": {
                    "success": True,
                    "issue": issue(
                        "JAC-247",
                        project={"name": "Bright Factory"},
                        state={"name": "Todo", "type": "unstarted"},
                        labels={"nodes": [{"name": "agent-eligible", "parent": None}]},
                    ),
                }
            }
        }

    client, requests = linear(handler)

    todo = capture_for_agent(
        client,
        AGENT_TEAM,
        "Add a tool call",
        description="Do it",
        priority="high",
        due_date="2026-12-31",
    )

    assert requests[0]["variables"]["input"] == {
        "teamId": "team-1",
        "title": "Add a tool call",
        "projectId": "project-bright-factory",
        "labelIds": ["label-agent-eligible"],
        "stateId": "state-todo",
        "description": "Do it",
        "priority": 2,
        "dueDate": "2026-12-31",
    }
    assert todo.identifier == "JAC-247"
    assert todo.status == "Todo"
    assert todo.project == "Bright Factory"


def test_capture_for_agent_needs_the_agent_project():
    team = {**AGENT_TEAM, "projects": {"nodes": TEAM["projects"]["nodes"]}}
    client, _ = linear(lambda body: pytest.fail("no request expected"))

    with pytest.raises(LinearError, match="no project named 'Bright Factory'"):
        capture_for_agent(client, team, "Add a tool call")


def test_capture_for_agent_needs_the_agent_label():
    team = {**AGENT_TEAM, "labels": {"nodes": TEAM["labels"]["nodes"]}}
    client, _ = linear(lambda body: pytest.fail("no request expected"))

    with pytest.raises(LinearError, match="no Linear label 'agent-eligible'"):
        capture_for_agent(client, team, "Add a tool call")


def test_capture_for_agent_needs_the_agent_status():
    team = {
        **AGENT_TEAM,
        "states": {"nodes": [s for s in TEAM["states"]["nodes"] if s["name"] != "Todo"]},
    }
    client, _ = linear(lambda body: pytest.fail("no request expected"))

    with pytest.raises(LinearError, match="no status named 'Todo'"):
        capture_for_agent(client, team, "Add a tool call")


def test_open_issues_follows_pages():
    pages = {
        None: {"nodes": [issue("JAC-1")], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}},
        "c1": {"nodes": [issue("JAC-2")], "pageInfo": {"hasNextPage": False, "endCursor": "c2"}},
    }
    client, requests = linear(lambda body: {"data": {"issues": pages[body["variables"]["after"]]}})

    issues = client.open_issues("JAC")

    assert [i["identifier"] for i in issues] == ["JAC-1", "JAC-2"]
    assert all(r["variables"]["key"] == "JAC" for r in requests)


def test_graphql_errors_raise():
    client, _ = linear(lambda body: {"errors": [{"message": "Authentication required"}]})

    with pytest.raises(LinearError, match="Authentication required"):
        client.team("JAC")


TEAM_RESPONSE = {"data": {"teams": {"nodes": [TEAM]}}}


def test_token_is_reused_until_near_expiry():
    fake = FakeLinear(lambda body: TEAM_RESPONSE)
    client = fake.client()

    client.team("JAC")
    fake.clock.now = 20 * 24 * 3600
    client.team("JAC")
    assert fake.tokens_issued == 1

    fake.clock.now = 29.5 * 24 * 3600
    client.team("JAC")
    assert fake.tokens_issued == 2


def test_a_rejected_token_is_replaced_once():
    fake = FakeLinear(lambda body: TEAM_RESPONSE)
    client = fake.client()
    client.team("JAC")

    fake.revoked.add("token-1")
    assert client.team("JAC") == TEAM
    assert fake.tokens_issued == 2

    fake.revoked.add("token-2")
    fake.revoked.add("token-3")
    with pytest.raises(LinearError, match="rejected the OAuth app's token"):
        client.team("JAC")


class SlowFakeLinear(FakeLinear):
    def _handle(self, request: httpx.Request) -> httpx.Response:
        time.sleep(0.05)
        return super()._handle(request)


def test_concurrent_calls_share_one_token():
    fake = SlowFakeLinear(lambda body: TEAM_RESPONSE)
    client = fake.client()

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: client.team("JAC"), range(4)))

    assert fake.tokens_issued == 1


def test_concurrent_401s_replace_the_token_once():
    fake = SlowFakeLinear(lambda body: TEAM_RESPONSE)
    client = fake.client()
    client.team("JAC")
    fake.revoked.add("token-1")

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: client.team("JAC"), range(4)))

    assert fake.tokens_issued == 2


def test_an_over_complex_query_is_reported_as_our_bug():
    client, _ = linear(lambda body: {"errors": [{"message": "Query too complex"}]})

    with pytest.raises(LinearError, match="linear-triage bug.*tell the user"):
        client.open_issues("JAC")


def test_missing_credentials_say_so():
    client = LinearClient("", "", http_client=httpx.Client(transport=httpx.MockTransport(
        lambda request: pytest.fail("no request expected")
    )))

    with pytest.raises(LinearError, match="LINEAR_CLIENT_ID and LINEAR_CLIENT_SECRET"):
        client.team("JAC")


def updating(issue_before: dict, issue_after: dict):
    def handler(body):
        if "issueUpdate" in body["query"]:
            return {"data": {"issueUpdate": {"success": True, "issue": issue_after}}}
        assert body["variables"] == {"id": issue_before["identifier"]}
        return {"data": {"issue": issue_before}}

    return linear(handler)


STAMPS = issue(
    "JAC-200",
    id="uuid-200",
    labels={
        "nodes": [
            {"id": "label-feature", "name": "Feature", "parent": None},
            {"id": "label-home", "name": "home", "parent": {"name": "Context"}},
        ]
    },
)


def test_update_replaces_only_context_labels():
    client, requests = updating(STAMPS, STAMPS)

    update(client, TEAM, "JAC-200", contexts=["out"], size="XS", status="todo", due_date="2026-12-24")

    update_request = requests[-1]
    assert update_request["variables"]["id"] == "uuid-200"
    assert update_request["variables"]["input"] == {
        "labelIds": ["label-feature", "label-out"],
        "estimate": 1,
        "stateId": "state-todo",
        "dueDate": "2026-12-24",
    }


def test_update_leaves_labels_alone_without_contexts():
    client, requests = updating(STAMPS, STAMPS)

    update(client, TEAM, "JAC-200", title="Buy forever stamps")

    assert requests[-1]["variables"]["input"] == {"title": "Buy forever stamps"}


def test_update_unknown_status_lists_statuses():
    client, _ = updating(STAMPS, STAMPS)

    with pytest.raises(
        LinearError, match="statuses: Backlog, Todo, In Progress, Done, Canceled, Merged"
    ):
        update(client, TEAM, "JAC-200", status="Someday")


def test_update_needs_a_field():
    client, _ = updating(STAMPS, STAMPS)

    with pytest.raises(LinearError, match="nothing to update"):
        update(client, TEAM, "JAC-200")


def test_complete_moves_to_the_first_completed_status():
    done = {**STAMPS, "state": {"name": "Done", "type": "completed"}}
    client, requests = updating(STAMPS, done)

    todo = complete(client, TEAM, "JAC-200")

    assert requests[-1]["variables"]["input"] == {"stateId": "state-done"}
    assert todo.status == "Done"


def test_start_assigns_the_app_and_moves_to_in_progress():
    in_progress = {
        **STAMPS,
        "state": {"name": "In Progress", "type": "started"},
        "branchName": "jac-200-buy-stamps",
    }

    def handler(body):
        query = body["query"]
        if "viewer" in query:
            return {"data": {"viewer": {"id": "app-user-1", "name": "Bright"}}}
        if "issueUpdate" in query:
            return {"data": {"issueUpdate": {"success": True, "issue": in_progress}}}
        assert body["variables"] == {"id": "JAC-200"}
        return {"data": {"issue": STAMPS}}

    client, requests = linear(handler)

    todo = start(client, TEAM, "JAC-200")

    assert requests[-1]["variables"] == {
        "id": "uuid-200",
        "input": {"stateId": "state-progress", "delegateId": "app-user-1"},
    }
    assert todo.status == "In Progress"
    assert todo.branch_name == "jac-200-buy-stamps"


def test_start_without_in_progress_uses_first_started_status():
    team = {
        **TEAM,
        "states": {
            "nodes": [
                {"id": "state-review", "name": "In Review", "type": "started", "position": 5},
                {"id": "state-doing", "name": "Doing", "type": "started", "position": 2},
                {"id": "state-todo", "name": "Todo", "type": "unstarted", "position": 1},
            ]
        },
    }

    def handler(body):
        query = body["query"]
        if "viewer" in query:
            return {"data": {"viewer": {"id": "app-user-1"}}}
        if "issueUpdate" in query:
            return {"data": {"issueUpdate": {"success": True, "issue": STAMPS}}}
        return {"data": {"issue": STAMPS}}

    client, requests = linear(handler)

    start(client, team, "JAC-200")

    assert requests[-1]["variables"]["input"]["stateId"] == "state-doing"


def test_unknown_issue_says_so():
    client, _ = linear(lambda body: {"errors": [{"message": "Entity not found: Issue"}]})

    with pytest.raises(LinearError, match="no Linear issue JAC-999"):
        complete(client, TEAM, "JAC-999")


TEAM_BRIGHT = {
    "id": "team-2",
    "key": "BRIGHT",
    "timezone": "America/New_York",
    "labels": {"nodes": []},
    "projects": {"nodes": []},
    "states": {
        "nodes": [
            {"id": "bright-state-backlog", "name": "Backlog", "type": "backlog", "position": 0},
            {"id": "bright-state-todo", "name": "Todo", "type": "unstarted", "position": 1},
            {"id": "bright-state-progress", "name": "In Progress", "type": "started", "position": 2},
            {"id": "bright-state-done", "name": "Done", "type": "completed", "position": 3},
        ]
    },
}

BRIGHT_ISSUE = issue("BRIGHT-7", id="uuid-bright-7", team={"key": "BRIGHT"})


def _team_handler(issue, updated):
    def handler(body):
        query = body["query"]
        if "query Team" in query:
            assert body["variables"]["key"] == "BRIGHT"
            return {"data": {"teams": {"nodes": [TEAM_BRIGHT]}}}
        if "issueUpdate" in query:
            return {"data": {"issueUpdate": {"success": True, "issue": updated}}}
        return {"data": {"issue": issue}}

    return handler


def test_start_resolves_the_state_from_the_issues_own_team():
    started = {**BRIGHT_ISSUE, "state": {"name": "In Progress", "type": "started"}}

    def handler(body):
        query = body["query"]
        if "query Team" in query:
            assert body["variables"]["key"] == "BRIGHT"
            return {"data": {"teams": {"nodes": [TEAM_BRIGHT]}}}
        if "viewer" in query:
            return {"data": {"viewer": {"id": "app-user-1", "name": "Bright"}}}
        if "issueUpdate" in query:
            return {"data": {"issueUpdate": {"success": True, "issue": started}}}
        return {"data": {"issue": BRIGHT_ISSUE}}

    client, requests = linear(handler)

    start(client, TEAM, "BRIGHT-7")

    assert requests[-1]["variables"] == {
        "id": "uuid-bright-7",
        "input": {"stateId": "bright-state-progress", "delegateId": "app-user-1"},
    }


def test_complete_resolves_the_state_from_the_issues_own_team():
    done = {**BRIGHT_ISSUE, "state": {"name": "Done", "type": "completed"}}
    client, requests = linear(_team_handler(BRIGHT_ISSUE, done))

    todo = complete(client, TEAM, "BRIGHT-7")

    assert requests[-1]["variables"]["input"] == {"stateId": "bright-state-done"}
    assert todo.status == "Done"


def test_update_resolves_status_from_the_issues_own_team():
    client, requests = linear(_team_handler(BRIGHT_ISSUE, BRIGHT_ISSUE))

    update(client, TEAM, "BRIGHT-7", status="todo")

    assert requests[-1]["variables"]["input"] == {"stateId": "bright-state-todo"}


def test_start_skips_the_team_lookup_when_the_issue_team_matches():
    in_progress = {
        **STAMPS,
        "state": {"name": "In Progress", "type": "started"},
        "team": {"key": "JAC"},
    }

    def handler(body):
        query = body["query"]
        assert "query Team" not in query, "the configured team should be reused, not refetched"
        if "viewer" in query:
            return {"data": {"viewer": {"id": "app-user-1", "name": "Bright"}}}
        if "issueUpdate" in query:
            return {"data": {"issueUpdate": {"success": True, "issue": in_progress}}}
        return {"data": {"issue": STAMPS}}

    client, requests = linear(handler)

    start(client, TEAM, "JAC-200")

    assert requests[-1]["variables"]["input"]["stateId"] == "state-progress"


def test_update_clears_the_due_date():
    client, requests = updating(STAMPS, STAMPS)

    update(client, TEAM, "JAC-200", clear_due_date=True)

    assert requests[-1]["variables"]["input"] == {"dueDate": None}


def test_update_refuses_a_due_date_and_clearing_it():
    client, _ = updating(STAMPS, STAMPS)

    with pytest.raises(LinearError, match="not both"):
        update(client, TEAM, "JAC-200", due_date="2026-12-24", clear_due_date=True)


def test_issue_detail_reads_description_labels_children_and_comments():
    from linear_triage.todos import details

    detailed = issue(
        "JAC-58",
        description="One list for work and home.",
        labels={
            "nodes": [
                {"id": "label-feature", "name": "Feature", "parent": None},
                {"id": "label-home", "name": "home", "parent": {"name": "Context"}},
            ]
        },
        parent={"identifier": "JAC-50", "title": "Music"},
        children={"nodes": [{"identifier": "JAC-59", "title": "Sync", "state": {"name": "Todo"}}]},
        comments={
            "nodes": [
                {"body": "later", "createdAt": "2026-12-18T10:00:00.000Z", "user": {"name": "Jack"}},
                {"body": "first", "createdAt": "2026-12-17T10:00:00.000Z", "user": None},
            ]
        },
    )
    client, requests = linear(lambda body: {"data": {"issue": detailed}})

    result = details(client.issue("JAC-58", detail=True))

    assert "comments(" in requests[0]["query"]
    assert result == {
        "description": "One list for work and home.",
        "labels": ["Feature"],
        "parent": {"identifier": "JAC-50", "title": "Music"},
        "sub_issues": [{"identifier": "JAC-59", "title": "Sync", "status": "Todo"}],
        "comments": [
            {"author": None, "created": "2026-12-17", "body": "first"},
            {"author": "Jack", "created": "2026-12-18", "body": "later"},
        ],
    }
