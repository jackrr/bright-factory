from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from linear_triage.client import LinearClient, LinearError

Context = Literal["home", "out", "computer", "phone"]
Size = Literal["XS", "S", "M", "L", "XL"]
Priority = Literal["urgent", "high", "medium", "low"]
Sort = Literal["due_date", "priority", "created"]

CONTEXT_GROUP = "Context"
# Linear stores T-shirt sizes as these points.
SIZE_ESTIMATES: dict[str, int] = {"XS": 1, "S": 2, "M": 3, "L": 5, "XL": 8}
SIZE_MINUTES: dict[str, int] = {"XS": 15, "S": 30, "M": 60, "L": 180, "XL": 240}
PRIORITIES: dict[str, int] = {"urgent": 1, "high": 2, "medium": 3, "low": 4}
PRIORITY_NAMES = {v: k for k, v in PRIORITIES.items()}

# What makes a ticket agent-eligible: the dev agent's [linear] loop source picks up
# unblocked issues in the team that carry the AGENT_LABEL label and sit in the AGENT_STATUS
# status (its label and status defaults match these). AGENT_PROJECT is the project such
# tickets land in. See agents/dev-linear.toml and the registry's [linear] source.
AGENT_PROJECT = "Bright Factory"
AGENT_LABEL = "agent-eligible"
AGENT_STATUS = "Todo"


@dataclass(frozen=True)
class Todo:
    identifier: str
    title: str
    url: str
    status: str
    project: str | None
    contexts: list[str]
    size: str | None
    priority: str | None
    due_date: date | None
    created: date
    description: str | None = None
    branch_name: str | None = None


def parse_todo(issue: dict[str, Any]) -> Todo:
    labels = issue.get("labels", {}).get("nodes", [])
    return Todo(
        description=issue.get("description"),
        branch_name=issue.get("branchName"),
        identifier=issue["identifier"],
        title=issue["title"],
        url=issue["url"],
        status=issue["state"]["name"],
        project=(issue.get("project") or {}).get("name"),
        contexts=[
            label["name"]
            for label in labels
            if (label.get("parent") or {}).get("name") == CONTEXT_GROUP
        ],
        size=size_of(issue.get("estimate")),
        priority=PRIORITY_NAMES.get(issue.get("priority") or 0),
        due_date=date.fromisoformat(issue["dueDate"]) if issue.get("dueDate") else None,
        created=datetime.fromisoformat(issue["createdAt"]).date(),
    )


def size_of(estimate: float | None) -> str | None:
    if estimate is None:
        return None
    for size, points in SIZE_ESTIMATES.items():
        if estimate <= points:
            return size
    return "XL"


def search(
    todos: list[Todo],
    *,
    project: str | None = None,
    contexts: list[str] | None = None,
    max_minutes: int | None = None,
    include_unsized: bool = True,
    due_before: date | None = None,
    due_after: date | None = None,
    has_due_date: bool | None = None,
    min_priority: str | None = None,
    statuses: list[str] | None = None,
    created_before: date | None = None,
    text: str | None = None,
    sort: str = "due_date",
) -> list[Todo]:
    def keep(t: Todo) -> bool:
        if project and (t.project or "").lower() != project.lower():
            return False
        if contexts and not set(t.contexts) & set(contexts):
            return False
        if max_minutes is not None:
            if t.size is None:
                if not include_unsized:
                    return False
            elif SIZE_MINUTES[t.size] > max_minutes:
                return False
        if has_due_date is not None and (t.due_date is not None) != has_due_date:
            return False
        if due_before and not (t.due_date and t.due_date <= due_before):
            return False
        if due_after and not (t.due_date and t.due_date >= due_after):
            return False
        if min_priority and _priority_rank(t) > PRIORITIES[min_priority]:
            return False
        if statuses and t.status.lower() not in {s.lower() for s in statuses}:
            return False
        if created_before and t.created > created_before:
            return False
        if text and text.lower() not in f"{t.title}\n{t.description or ''}".lower():
            return False
        return True

    return sorted(filter(keep, todos), key=_SORT_KEYS[sort])


def _priority_rank(t: Todo) -> int:
    return PRIORITIES.get(t.priority or "", len(PRIORITIES) + 1)


def _number(t: Todo) -> int:
    return int(t.identifier.rsplit("-", 1)[-1])


_SORT_KEYS = {
    "due_date": lambda t: (t.due_date is None, t.due_date or date.max, _priority_rank(t), _number(t)),
    "priority": lambda t: (_priority_rank(t), t.due_date is None, t.due_date or date.max, _number(t)),
    "created": lambda t: (t.created, _number(t)),
}


def details(issue: dict[str, Any]) -> dict[str, Any]:
    return {
        "description": issue.get("description") or "",
        "labels": [
            label["name"]
            for label in issue.get("labels", {}).get("nodes", [])
            if (label.get("parent") or {}).get("name") != CONTEXT_GROUP
        ],
        "parent": issue.get("parent"),
        "sub_issues": [
            {"identifier": c["identifier"], "title": c["title"], "status": c["state"]["name"]}
            for c in (issue.get("children") or {}).get("nodes", [])
        ],
        "comments": [
            {
                "author": (c.get("user") or {}).get("name"),
                "created": datetime.fromisoformat(c["createdAt"]).date().isoformat(),
                "body": c["body"],
            }
            for c in sorted(
                (issue.get("comments") or {}).get("nodes", []), key=lambda c: c["createdAt"]
            )
        ],
    }


def open_projects(team: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"name": p["name"], "description": p.get("description") or ""}
        for p in team["projects"]["nodes"]
        if (p.get("status") or {}).get("type") not in ("completed", "canceled")
    ]


def today_for(team: dict[str, Any]) -> date:
    return datetime.now(ZoneInfo(team.get("timezone") or "UTC")).date()


def capture(
    client: LinearClient,
    team: dict[str, Any],
    title: str,
    *,
    project: str | None = None,
    contexts: list[str] | None = None,
    size: str | None = None,
    priority: str | None = None,
    due_date: str | None = None,
    description: str | None = None,
) -> Todo:
    input = {
        "teamId": team["id"],
        "title": title,
        **_fields(team, project=project, size=size, priority=priority, due_date=due_date, description=description),
    }
    if contexts:
        input["labelIds"] = [_context_label_id(team, c) for c in contexts]
    return parse_todo(client.create_issue(input))


def capture_for_agent(
    client: LinearClient,
    team: dict[str, Any],
    title: str,
    *,
    description: str | None = None,
    priority: str | None = None,
    due_date: str | None = None,
) -> Todo:
    """Capture a todo the dev agent's loop can pick up: in the agent project, carrying the
    agent label and in the agent status, so Linear shows it as agent-eligible."""
    input = {
        "teamId": team["id"],
        "title": title,
        "projectId": _project_id(team, AGENT_PROJECT),
        "labelIds": [_label_id(team, AGENT_LABEL)],
        "stateId": _state_id(team, AGENT_STATUS),
        **_fields(
            team,
            project=None,
            size=None,
            priority=priority,
            due_date=due_date,
            description=description,
        ),
    }
    return parse_todo(client.create_issue(input))


def update(
    client: LinearClient,
    team: dict[str, Any],
    identifier: str,
    *,
    title: str | None = None,
    project: str | None = None,
    contexts: list[str] | None = None,
    size: str | None = None,
    priority: str | None = None,
    due_date: str | None = None,
    status: str | None = None,
    clear_due_date: bool = False,
    description: str | None = None,
) -> Todo:
    issue = client.issue(identifier)
    input = _fields(
        team, project=project, size=size, priority=priority, due_date=due_date, description=description
    )
    if title:
        input["title"] = title
    if clear_due_date:
        if due_date:
            raise LinearError("give due_date or clear_due_date, not both")
        input["dueDate"] = None
    if status:
        input["stateId"] = _state_id(_issue_team(client, team, issue), status)
    if contexts is not None:
        others = [
            label["id"]
            for label in issue["labels"]["nodes"]
            if (label.get("parent") or {}).get("name") != CONTEXT_GROUP
        ]
        input["labelIds"] = others + [_context_label_id(team, c) for c in contexts]
    if not input:
        raise LinearError("nothing to update: give at least one field to change")
    return parse_todo(client.update_issue(issue["id"], input))


def start(client: LinearClient, team: dict[str, Any], identifier: str) -> Todo:
    issue = client.issue(identifier)
    viewer = client.viewer()
    in_progress = _started_state(_issue_team(client, team, issue))
    updated = client.update_issue(
        issue["id"], {"stateId": in_progress["id"], "delegateId": viewer["id"]}
    )
    return parse_todo(updated)


def complete(client: LinearClient, team: dict[str, Any], identifier: str) -> Todo:
    issue = client.issue(identifier)
    done = min(
        (
            s
            for s in _issue_team(client, team, issue)["states"]["nodes"]
            if s["type"] == "completed"
        ),
        key=lambda s: s["position"],
        default=None,
    )
    if done is None:
        raise LinearError("the team has no completed status")
    return update(client, team, identifier, status=done["name"])


def _issue_team(client: LinearClient, team: dict[str, Any], issue: dict[str, Any]) -> dict[str, Any]:
    """Linear's workflow states are team-scoped, so a ticket's status must be resolved
    from the ticket's own team rather than the configured one. Falls back to the
    configured team when Linear doesn't say which team the ticket belongs to."""
    key = (issue.get("team") or {}).get("key")
    if not key or key == team.get("key"):
        return team
    return client.team(key)


def _started_state(team: dict[str, Any]) -> dict[str, Any]:
    started = [s for s in team["states"]["nodes"] if s["type"] == "started"]
    in_progress = next((s for s in started if s["name"].lower() == "in progress"), None)
    if in_progress:
        return in_progress
    if not started:
        raise LinearError("the team has no started status")
    return min(started, key=lambda s: s["position"])


def _fields(
    team: dict[str, Any],
    *,
    project: str | None,
    size: str | None,
    priority: str | None,
    due_date: str | None,
    description: str | None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if description:
        fields["description"] = description
    if project:
        fields["projectId"] = _project_id(team, project)
    if size:
        fields["estimate"] = SIZE_ESTIMATES[size]
    if priority:
        fields["priority"] = PRIORITIES[priority]
    if due_date:
        fields["dueDate"] = date.fromisoformat(due_date).isoformat()
    return fields


def _state_id(team: dict[str, Any], name: str) -> str:
    states = sorted(team["states"]["nodes"], key=lambda s: s["position"])
    for s in states:
        if s["name"].lower() == name.lower():
            return s["id"]
    names = ", ".join(s["name"] for s in states)
    raise LinearError(f"no status named {name!r}; statuses: {names}")


def _project_id(team: dict[str, Any], name: str) -> str:
    for p in team["projects"]["nodes"]:
        if p["name"].lower() == name.lower():
            return p["id"]
    names = ", ".join(p["name"] for p in open_projects(team))
    raise LinearError(f"no project named {name!r}; open projects: {names}")


def _context_label_id(team: dict[str, Any], context: str) -> str:
    for label in team["labels"]["nodes"]:
        if (label.get("parent") or {}).get("name") == CONTEXT_GROUP and label["name"] == context:
            return label["id"]
    raise LinearError(f"no {CONTEXT_GROUP} label {context!r} in Linear")


def _label_id(team: dict[str, Any], name: str) -> str:
    for label in team["labels"]["nodes"]:
        if label["name"].lower() == name.lower():
            return label["id"]
    names = ", ".join(label["name"] for label in team["labels"]["nodes"])
    raise LinearError(f"no Linear label {name!r}; labels: {names}")
