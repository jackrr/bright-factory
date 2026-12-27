from datetime import date

import pytest

from linear_triage.todos import Todo, open_projects, parse_todo, search, size_of

TODAY = date(2026, 12, 19)


def todo(identifier="JAC-1", **fields) -> Todo:
    defaults = dict(
        title="A todo",
        url=f"https://linear.app/x/issue/{identifier}",
        status="Backlog",
        project="Home",
        contexts=[],
        size=None,
        priority=None,
        due_date=None,
        created=TODAY,
    )
    return Todo(identifier=identifier, **{**defaults, **fields})


def ids(todos: list[Todo]) -> list[str]:
    return [t.identifier for t in todos]


def test_parse_todo_reads_contexts_size_and_dates():
    parsed = parse_todo(
        {
            "identifier": "JAC-7",
            "title": "Fix the gate",
            "url": "https://linear.app/x/issue/JAC-7",
            "priority": 2,
            "estimate": 3,
            "dueDate": "2026-12-24",
            "createdAt": "2026-11-16T14:39:07.697Z",
            "branchName": "jac-7-fix-the-gate",
            "state": {"name": "Todo", "type": "unstarted"},
            "project": {"name": "Home"},
            "labels": {
                "nodes": [
                    {"name": "home", "parent": {"name": "Context"}},
                    {"name": "Feature", "parent": None},
                ]
            },
        }
    )

    assert parsed.contexts == ["home"]
    assert parsed.size == "M"
    assert parsed.priority == "high"
    assert parsed.due_date == date(2026, 12, 24)
    assert parsed.created == date(2026, 11, 16)
    assert parsed.project == "Home"
    assert parsed.status == "Todo"
    assert parsed.branch_name == "jac-7-fix-the-gate"


@pytest.mark.parametrize(
    "estimate,size", [(None, None), (1, "XS"), (2, "S"), (3, "M"), (4, "L"), (5, "L"), (8, "XL"), (21, "XL")]
)
def test_size_of(estimate, size):
    assert size_of(estimate) == size


def test_no_filters_keeps_everything():
    assert ids(search([todo("JAC-2"), todo("JAC-1")])) == ["JAC-1", "JAC-2"]


def test_contexts_match_any():
    phone = todo("JAC-1", contexts=["phone"])
    both = todo("JAC-2", contexts=["home", "computer"])
    none = todo("JAC-3")

    assert ids(search([phone, both, none], contexts=["phone", "home"])) == ["JAC-1", "JAC-2"]


def test_max_minutes_with_and_without_unsized():
    quick = todo("JAC-1", size="XS")
    long = todo("JAC-2", size="L")
    unsized = todo("JAC-3")

    assert ids(search([quick, long, unsized], max_minutes=30)) == ["JAC-1", "JAC-3"]
    assert ids(search([quick, long, unsized], max_minutes=30, include_unsized=False)) == ["JAC-1"]


def test_due_date_filters():
    overdue = todo("JAC-1", due_date=date(2026, 12, 10))
    next_week = todo("JAC-2", due_date=date(2026, 12, 26))
    later = todo("JAC-3", due_date=date(2027, 2, 1))
    undated = todo("JAC-4")
    all_ = [overdue, next_week, later, undated]

    assert ids(search(all_, due_before=date(2026, 12, 26))) == ["JAC-1", "JAC-2"]
    assert ids(search(all_, due_after=TODAY)) == ["JAC-2", "JAC-3"]
    assert ids(search(all_, has_due_date=False)) == ["JAC-4"]
    assert ids(search(all_, has_due_date=True)) == ["JAC-1", "JAC-2", "JAC-3"]


def test_min_priority_leaves_out_unprioritised():
    urgent = todo("JAC-1", priority="urgent")
    high = todo("JAC-2", priority="high")
    low = todo("JAC-3", priority="low")
    none = todo("JAC-4")

    assert ids(search([urgent, high, low, none], min_priority="high")) == ["JAC-1", "JAC-2"]


def test_project_status_age_and_text():
    gate = todo("JAC-1", title="Fix the gate", status="In Progress", created=date(2026, 9, 1))
    stamps = todo("JAC-2", title="Buy stamps", project="Errands")

    assert ids(search([gate, stamps], project="errands")) == ["JAC-2"]
    assert ids(search([gate, stamps], statuses=["in progress"])) == ["JAC-1"]
    assert ids(search([gate, stamps], created_before=date(2026, 11, 1))) == ["JAC-1"]
    assert ids(search([gate, stamps], text="GATE")) == ["JAC-1"]


def test_sorts():
    a = todo("JAC-1", priority="low", due_date=date(2026, 12, 20), created=date(2026, 12, 1))
    b = todo("JAC-2", priority="urgent", created=date(2026, 10, 1))
    c = todo("JAC-3", priority="high", due_date=date(2026, 12, 30), created=date(2026, 11, 1))
    d = todo("JAC-10", due_date=date(2026, 12, 20), created=date(2026, 12, 1))

    assert ids(search([a, b, c, d], sort="due_date")) == ["JAC-1", "JAC-10", "JAC-3", "JAC-2"]
    assert ids(search([a, b, c, d], sort="priority")) == ["JAC-2", "JAC-3", "JAC-1", "JAC-10"]
    assert ids(search([a, b, c, d], sort="created")) == ["JAC-2", "JAC-3", "JAC-1", "JAC-10"]


def test_open_projects_skips_finished():
    team = {
        "projects": {
            "nodes": [
                {"id": "1", "name": "Home", "description": "", "status": {"type": "backlog"}},
                {"id": "2", "name": "Old", "description": "", "status": {"type": "completed"}},
                {"id": "3", "name": "Dropped", "description": None, "status": {"type": "canceled"}},
            ]
        }
    }

    assert open_projects(team) == [{"name": "Home", "description": ""}]


def test_text_matches_description():
    playlist = todo("JAC-1", title="Auto playlists", description="Pull from Jellyfin tags")
    other = todo("JAC-2", title="Fix the gate")

    assert ids(search([playlist, other], text="jellyfin")) == ["JAC-1"]
