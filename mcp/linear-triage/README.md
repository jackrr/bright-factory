# linear-triage

MCP server that makes Linear the user's todo system: it captures todos as issues in one team, changes and completes them, and searches the open ones.

## Tools

- `list_projects`: the team's open projects, so a new todo lands in the right one.
- `add_todo`: create an issue with a project, Context labels, a size, priority, due date and description.
- `add_agent_todo`: create an issue the dev agent's loop picks up — it lands in the `Bright Factory` project, carries the `agent-eligible` label and sits in `Todo` status — with an optional priority and due date.
- `update_todo`: change any of those, the title or the status, by identifier (e.g. `JAC-12`). Contexts replace the todo's Context labels and leave its other labels alone; `clear_due_date` removes the due date.
- `start_todo`: take on a ticket: assign it to the app (Linear delegates it to the app user) and move it to In Progress; returns its suggested `branch_name`.
- `complete_todo`: move a todo to the team's Done status.
- `search_todos`: open issues filtered by any mix of project, contexts, time available (size fits `max_minutes`, unsized kept unless `include_unsized` is false), due date range or presence, minimum priority, status, created before and text in the title or description; sorted by due date, priority or age. It returns today's date in the team's timezone, how many matched, and up to `limit` todos, each with `days_until_due` and `age_days`.
- `get_todos`: todos in full by identifier, in any status: description, non-context labels, parent, sub-issues and comments.

The server doesn't rank todos. Deciding what to do soon or right now is left to the agent, which can call `search_todos` with whatever filters fit the question, as many times as it needs.

## Linear setup

- **Contexts** are the child labels of the team's `Context` label group: `home`, `out`, `computer`, `phone`.
- **Sizes** are Linear's T-shirt estimates, which the team must have turned on (Team settings → Estimates → T-shirt sizes). They read as time: XS ≤15 min, S ≤30 min, M ≤1 h, L ≤3 h, XL half a day or more.
- **Today** is the date in the team's timezone.
- **Access** is as an OAuth app, not a user. Create one in Settings → Administration → API → OAuth applications and turn on client credentials tokens. The server exchanges its client ID and secret for a 30-day `read,write,app:assignable` token acting as the app, renews it a day before it expires or when Linear answers 401, and so reaches only public teams. Todos it creates show the app as their creator; `start_todo` delegates the issue to the app and moves it to In Progress.

## Configuration

- `LINEAR_CLIENT_ID`, `LINEAR_CLIENT_SECRET` (required): the OAuth app's credentials.
- `LINEAR_TEAM_KEY`: the team todos live in; default `JAC`.

It serves MCP over HTTP at `/mcp`, stateless, on the unix socket systemd passes it (socket activation); the NixOS module's `services.bright-registry.mcp.<name>` runs it so. A secret variable can instead be a systemd credential of the same name, which it reads first. Tests run offline: `uv run pytest mcp/linear-triage`.
