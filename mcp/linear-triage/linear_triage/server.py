from datetime import date

from mcp.server.mcpserver import MCPServer

from linear_triage import todos, tracing
from linear_triage.client import LinearClient, LinearError
from linear_triage.config import Config, load_config
from linear_triage.serve import serve
from linear_triage.todos import Context, Priority, Size, Sort, Todo

mcp = MCPServer(
    "linear-triage",
    instructions=(
        "The user's todos, kept as Linear issues. To capture a todo, call list_projects "
        "and pick the project it belongs to, the Contexts it can be done in (home, out, "
        "computer, phone) and a rough size (XS <=15 min, S <=30 min, M <=1 h, L <=3 h, "
        "XL half a day or more), then add_todo. To queue work for the dev agent, call "
        "add_agent_todo: it creates the ticket in the Bright Factory project with the "
        "agent-eligible label in Todo status, so the agent's loop picks it up. To find "
        "todos, call search_todos with "
        "whatever filters fit the question (where the user is, how much time they have, "
        "what's due, what's important, what has sat a long time), as many times as "
        "it takes, and use your judgement on what to suggest. search_todos returns no "
        "descriptions: to read what todos say, or to plan work from them, pass their "
        "identifiers to get_todos. To mark a todo done call "
        "complete_todo; to change it, update_todo. Both take its identifier, e.g. JAC-12. "
        "To take on a ticket, call start_todo, which assigns it to the app and moves it "
        "to In Progress; it returns branch_name, the branch name to use for its pull request. "
        "If a call fails, tell the user; never list todos you didn't get from these tools."
    ),
)

_context: tuple[Config, LinearClient] | None = None


def _get_context() -> tuple[Config, LinearClient]:
    global _context
    if _context is None:
        config = load_config()
        _context = config, LinearClient(config.client_id, config.client_secret)
    return _context


def _todo_to_dict(todo: Todo, today: date) -> dict:
    return {
        "identifier": todo.identifier,
        "title": todo.title,
        "url": todo.url,
        "status": todo.status,
        "project": todo.project,
        "contexts": todo.contexts,
        "size": todo.size,
        "priority": todo.priority,
        "due_date": todo.due_date.isoformat() if todo.due_date else None,
        "days_until_due": (todo.due_date - today).days if todo.due_date else None,
        "created": todo.created.isoformat(),
        "age_days": (today - todo.created).days,
        "branch_name": todo.branch_name,
    }


def _date(name: str, value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise LinearError(f"{name} must be YYYY-MM-DD, got {value!r}") from e


@mcp.tool()
def list_projects() -> list[dict]:
    """The open Linear projects a todo can go in, with their descriptions."""
    config, client = _get_context()
    return todos.open_projects(client.team(config.team_key))


@mcp.tool()
def add_todo(
    title: str,
    project: str | None = None,
    contexts: list[Context] | None = None,
    size: Size | None = None,
    priority: Priority | None = None,
    due_date: str | None = None,
    description: str | None = None,
) -> dict:
    """Capture a todo as a Linear issue. project is a name from list_projects. contexts
    are where it can be done. size is a rough estimate: XS <=15 min, S <=30 min,
    M <=1 h, L <=3 h, XL half a day or more. due_date is YYYY-MM-DD."""
    config, client = _get_context()
    team = client.team(config.team_key)
    todo = todos.capture(
        client,
        team,
        title,
        project=project,
        contexts=contexts,
        size=size,
        priority=priority,
        due_date=due_date,
        description=description,
    )
    return _todo_to_dict(todo, todos.today_for(team))


@mcp.tool()
def add_agent_todo(
    title: str,
    description: str | None = None,
    priority: Priority | None = None,
    due_date: str | None = None,
) -> dict:
    """Capture a todo as a Linear issue the dev agent's loop picks up: it lands in the
    Bright Factory project, carries the agent-eligible label and sits in Todo status, so
    the agent can start on it. priority and due_date (YYYY-MM-DD) are optional."""
    config, client = _get_context()
    team = client.team(config.team_key)
    todo = todos.capture_for_agent(
        client,
        team,
        title,
        description=description,
        priority=priority,
        due_date=due_date,
    )
    return _todo_to_dict(todo, todos.today_for(team))


@mcp.tool()
def update_todo(
    identifier: str,
    title: str | None = None,
    project: str | None = None,
    contexts: list[Context] | None = None,
    size: Size | None = None,
    priority: Priority | None = None,
    due_date: str | None = None,
    status: str | None = None,
    clear_due_date: bool = False,
    description: str | None = None,
) -> dict:
    """Change a todo by its identifier, e.g. JAC-12. Only the fields given change.
    contexts replaces the todo's contexts; [] removes them all. status is a status name
    such as Backlog, Todo or In Progress. clear_due_date removes the due date.
    description replaces the whole description."""
    config, client = _get_context()
    team = client.team(config.team_key)
    todo = todos.update(
        client,
        team,
        identifier,
        title=title,
        project=project,
        contexts=contexts,
        size=size,
        priority=priority,
        due_date=due_date,
        status=status,
        clear_due_date=clear_due_date,
        description=description,
    )
    return _todo_to_dict(todo, todos.today_for(team))


@mcp.tool()
def start_todo(identifier: str) -> dict:
    """Take on a ticket by its identifier, e.g. JAC-12: assign it to the app and move it
    to In Progress. Returns branch_name, Linear's suggested git branch name."""
    config, client = _get_context()
    team = client.team(config.team_key)
    return _todo_to_dict(todos.start(client, team, identifier), todos.today_for(team))


@mcp.tool()
def get_todos(identifiers: list[str]) -> list[dict]:
    """Read todos in full by identifier, e.g. ["JAC-12", "JAC-14"], whatever their
    status: each with its description, labels other than contexts, parent, sub-issues
    and comments (oldest first)."""
    config, client = _get_context()
    today = todos.today_for(client.team(config.team_key))
    result = []
    for identifier in identifiers:
        issue = client.issue(identifier, detail=True)
        result.append({**_todo_to_dict(todos.parse_todo(issue), today), **todos.details(issue)})
    return result


@mcp.tool()
def complete_todo(identifier: str) -> dict:
    """Mark a todo done by its identifier, e.g. JAC-12."""
    config, client = _get_context()
    team = client.team(config.team_key)
    return _todo_to_dict(todos.complete(client, team, identifier), todos.today_for(team))


@mcp.tool()
def search_todos(
    project: str | None = None,
    contexts: list[Context] | None = None,
    max_minutes: int | None = None,
    include_unsized: bool = True,
    due_before: str | None = None,
    due_after: str | None = None,
    has_due_date: bool | None = None,
    min_priority: Priority | None = None,
    statuses: list[str] | None = None,
    created_before: str | None = None,
    text: str | None = None,
    sort: Sort = "due_date",
    limit: int = 25,
) -> dict:
    """Search open todos. Every filter is optional and they combine:
    - contexts: labelled with any of these.
    - max_minutes: size fits in this many minutes (XS 15, S 30, M 60, L 180, XL 240);
      include_unsized keeps todos with no size.
    - due_before / due_after (YYYY-MM-DD, inclusive), has_due_date.
    - min_priority: this priority or higher (urgent > high > medium > low); todos with
      no priority are left out.
    - statuses: status names, e.g. ["In Progress"].
    - created_before (YYYY-MM-DD): todos that have been open since before then.
    - text: in the title or description.
    sort is due_date (soonest first, undated last), priority (highest first) or
    created (oldest first). Returns today's date in the team's timezone, how many
    todos matched, and up to limit of them, each with days_until_due (negative when
    overdue) and age_days."""
    config, client = _get_context()
    team = client.team(config.team_key)
    today = todos.today_for(team)
    matches = todos.search(
        [todos.parse_todo(i) for i in client.open_issues(config.team_key)],
        project=project,
        contexts=contexts,
        max_minutes=max_minutes,
        include_unsized=include_unsized,
        due_before=_date("due_before", due_before),
        due_after=_date("due_after", due_after),
        has_due_date=has_due_date,
        min_priority=min_priority,
        statuses=statuses,
        created_before=_date("created_before", created_before),
        text=text,
        sort=sort,
    )
    return {
        "today": today.isoformat(),
        "matching": len(matches),
        "todos": [_todo_to_dict(t, today) for t in matches[:limit]],
    }


def main() -> None:
    tracing.setup(mcp)
    serve(mcp)


if __name__ == "__main__":
    main()
