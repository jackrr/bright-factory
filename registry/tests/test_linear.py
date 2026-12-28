import json

import httpx
import pytest

from bright_registry.linear import Linear, LinearError

pytestmark = pytest.mark.anyio


def issue(identifier="JAC-123", **fields):
    return {
        "id": "issue-uuid",
        "identifier": identifier,
        "title": "Fix the thing",
        "url": f"https://linear.app/x/issue/{identifier}",
        "description": "Do it.",
        "priority": 2,
        "estimate": 3,
        "dueDate": "2026-12-30",
        "createdAt": "2026-12-20T12:00:00.000Z",
        "updatedAt": "2026-12-21T12:00:00.000Z",
        "branchName": f"jac-{identifier.rsplit('-', 1)[-1]}-fix-the-thing",
        "state": {"name": "Todo"},
        "project": {"name": "Bright Factory"},
        "labels": {"nodes": [{"name": "agent-eligible"}, {"name": "Feature"}]},
        **fields,
    }


class FakeLinear:
    """Linear's token endpoint and eligible-issues query."""

    def __init__(self, pages=None, reject=()):
        self.pages = pages or {None: ([issue()], None)}
        self.reject = set(reject)
        self.tokens_issued = 0
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            self.tokens_issued += 1
            return httpx.Response(
                200,
                json={"access_token": f"token-{self.tokens_issued}", "expires_in": 2591999},
            )
        assert request.url.path == "/graphql"
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token in self.reject:
            return httpx.Response(401, json={"errors": [{"message": "Authentication required"}]})
        body = json.loads(request.content)
        self.requests.append(body)
        nodes, cursor = self.pages[body["variables"]["after"]]
        return httpx.Response(
            200,
            json={
                "data": {
                    "issues": {
                        "nodes": nodes,
                        "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
                    }
                }
            },
        )


async def test_poll_emits_eligible_issues_sorted_with_their_fields():
    pages = {
        None: ([issue("JAC-10"), issue("JAC-2")], "page-2"),
        "page-2": ([issue("JAC-3")], None),
    }
    api = FakeLinear(pages)
    linear = Linear("client-id", "client-secret", team_key="JAC", transport=httpx.MockTransport(api))
    events = []
    await linear.poll(events.append)
    await linear.aclose()

    assert [e.fields["identifier"] for e in events] == ["JAC-2", "JAC-3", "JAC-10"]
    assert api.tokens_issued == 1
    assert [r["variables"] for r in api.requests] == [
        {"team": "JAC", "state": "Todo", "label": "agent-eligible", "after": None},
        {"team": "JAC", "state": "Todo", "label": "agent-eligible", "after": "page-2"},
    ]
    assert "hasBlockedByRelations" in api.requests[0]["query"]
    assert "branchName" in api.requests[0]["query"]
    event = events[0]
    assert event.source == "linear"
    assert event.fields == {
        "type": "issue.eligible",
        "id": "JAC-2",
        "identifier": "JAC-2",
        "title": "Fix the thing",
        "url": "https://linear.app/x/issue/JAC-2",
        "description": "Do it.",
        "state": "Todo",
        "labels": "agent-eligible, Feature",
        "project": "Bright Factory",
        "priority": "high",
        "estimate": "3",
        "due_date": "2026-12-30",
        "created_at": "2026-12-20T12:00:00.000Z",
        "updated_at": "2026-12-21T12:00:00.000Z",
        "branch_name": "jac-2-fix-the-thing",
    }


async def test_poll_uses_the_configured_team_label_and_status():
    api = FakeLinear({None: ([], None)})
    linear = Linear(
        "id",
        "secret",
        team_key="ENG",
        label="dev-agent",
        status="Ready",
        transport=httpx.MockTransport(api),
    )
    await linear.poll(lambda e: None)
    await linear.aclose()

    assert api.requests[0]["variables"] == {
        "team": "ENG",
        "state": "Ready",
        "label": "dev-agent",
        "after": None,
    }


async def test_poll_without_a_team_asks_for_the_whole_org_whatever_the_projects():
    api = FakeLinear({None: ([issue("WED-4", project={"name": "Wedding"})], None)})
    linear = Linear("id", "secret", transport=httpx.MockTransport(api))
    events = []
    await linear.poll(events.append)
    await linear.aclose()

    assert "team" not in api.requests[0]["query"]
    assert api.requests[0]["variables"] == {
        "state": "Todo",
        "label": "agent-eligible",
        "after": None,
    }
    assert [e.fields["identifier"] for e in events] == ["WED-4"]
    assert events[0].fields["project"] == "Wedding"


async def test_poll_refreshes_a_rejected_token_once():
    api = FakeLinear(reject={"token-1"})
    linear = Linear("id", "secret", transport=httpx.MockTransport(api))
    events = []
    await linear.poll(events.append)
    await linear.aclose()

    assert api.tokens_issued == 2
    assert [e.fields["identifier"] for e in events] == ["JAC-123"]


async def test_graphql_errors_raise():
    def handler(request):
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        return httpx.Response(200, json={"errors": [{"message": "bad filter"}]})

    linear = Linear("id", "secret", transport=httpx.MockTransport(handler))
    with pytest.raises(LinearError, match="bad filter"):
        await linear.poll(lambda e: None)
    await linear.aclose()
