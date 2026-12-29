# bright-factory

One repo for the Bright Factory orchestrator, its protocol, agents, tools and clients. They share one contract and change together.

## Layout

| Path | What lives there |
| --- | --- |
| `protocol/` | The contract: chat API, message parts, sessions-tool schemas. JSON Schema in `protocol/schemas/` is the source of truth; Python and TypeScript types are generated from it. |
| `registry/` | Sessions, mailboxes, routing, ACP client, sessions MCP server, chat API server and notifier. One deployable; the chat API is the registry's client-facing side, kept as its own module. |
| `agents/assistant/` | The assistant's prompt and skills, for an ACP harness (opencode) to run, and the Deep Agents spike's findings. |
| `agents/dev/` | The dev agent, which turns a request to the assistant into a pull request on this repo: its prompt and setup. |
| `agents/memory.md` | The instructions every agent session opens with: the memory write policy for the Graphiti MCP server, how to handle tool failures, and how to reply. |
| `agents/code-review.toml` | The code review loop, as data: see [Loops](#loops). |
| `agents/dev-linear.toml` | The dev agent's loop on Linear tickets: see [Loops](#loops). |
| `mcp/` | MCP servers: movies (watchlist and recommendations), linear-triage (todo capture and triage), jellyfin-mcp (the music library). |
| `sandboxes/` | How agent sessions run sandboxed: podman containers with an egress proxy, and their setup. Devcontainer manifests (per-app `devcontainer.json` files stay in each app's repo) will produce sandbox images. |
| `clients/tui/` | Terminal chat client. |
| `clients/emacs/` | Emacs chat client. Reads plain JSON; installs from this subdirectory with straight.el. |
| `clients/web/` | Browser chat client (TypeScript). |
| `nix/` | NixOS module and build helpers for the root `flake.nix`. |

## Decisions

- **`protocol/` is the contract.** Schemas are defined once; types are generated for Python and TypeScript.
- **Registry and chat API are one service**, as separate modules.
- **Notifications are server-side.** The registry's notifier messages Telegram when a conversation becomes `needs-me` or `failed`, or `done` for one I started. Clients only receive.
- **Graphiti stays outside**, as its own self-hosted service.
- **MCP servers run as services of their own**, each with only its own credentials, on a unix socket only the registry can open. Agents reach them through their proxy. See [MCP servers](#mcp-servers).
- **Agents run sandboxed.** Each session gets its own podman container with no network and no secrets. Its only way out is an egress proxy in the registry that allowlists hosts and adds credentials, the model gateway's included. See [`sandboxes/README.md`](sandboxes/README.md).
- **Languages:** Python for the registry and assistant, TypeScript for the web client, elisp for Emacs. The Nix flake builds everything.

## Protocol

Edit the schemas in `protocol/schemas/`, then regenerate:

```sh
nix run .#gen-protocol
```

This writes `protocol/python/src/bright_protocol/*_schema.py` (pydantic, via datamodel-code-generator) and `protocol/typescript/src/*.ts` (via json-schema-to-typescript). Generated files are committed; `nix flake check` fails if they are stale.

## Development

```sh
nix develop
uv sync --all-packages
uv run pytest
```

The Python packages form one uv workspace (`protocol/python`, `registry`, `mcp/movies`, `mcp/linear-triage`, `mcp/jellyfin-mcp`). The browser client builds with npm; see [`clients/web/README.md`](clients/web/README.md).

## Build and deploy

```sh
nix build .#registry
nix build .#movies
nix build .#linear-triage
nix build .#jellyfin-mcp
nix build .#web-search
nix build .#web
nix flake check
```

The flake exports `packages.x86_64-linux.registry`, `packages.x86_64-linux.movies` (the movies MCP server), `packages.x86_64-linux.linear-triage` (the todo MCP server), `packages.x86_64-linux.jellyfin-mcp` (the music library MCP server), `packages.x86_64-linux.web-search` (the Brave web search MCP server), `packages.x86_64-linux.web` (the browser client) and `nixosModules.default`, which defines `services.bright-registry` (`enable`, `host`, `port`; `webPackage`, the browser client served at `/`, default `packages.web`; default `127.0.0.1:8100`; `settings` for the registry's TOML config, e.g. the ACP harness commands and the Telegram chat, see `registry/src/bright_registry/config.py`; `telegramBotTokenFile` for the bot's token; `githubAppKeyFile` and `githubWebhookSecretFile` for the loops' GitHub App; `mcp.<name>` for MCP servers, see [MCP servers](#mcp-servers); `agentPackages`, put on the service's PATH for the harness commands, e.g. `pkgs.claude-agent-acp`; `environmentFile` for the registry's secrets, e.g. `CLAUDE_CODE_OAUTH_TOKEN`, which the sandboxes' proxy can add to agents' requests; `readWritePaths` for directories agents may write besides the state directory, which is also their `HOME` and default `cwd`; `sandbox.enable` and `sandbox.images` to run each session of a harness with `sandbox` settings in a podman container of its own, see [`sandboxes/README.md`](sandboxes/README.md)). `firewallInterfaces` opens the port on the given interfaces; with `host = "0.0.0.0"` and `firewallInterfaces = [ "tailscale0" ]` the chat API is reachable over the tailnet. The module also installs a `bright-registry` admin command that runs the CLI as the service user, e.g. `sudo bright-registry add-device phone`. A host that imports the module deploys a new version by bumping this flake input.

## Tracing

With `[tracing]` in the registry config (`endpoint`, an OTLP/HTTP traces URL such as Phoenix's; `project`, the Phoenix project, default `bright-factory`; `ui_url`, the Phoenix UI's base URL, which clients link each session's trace to), the registry sends OTel spans using the GenAI semantic conventions. Each turn is one trace, rooted at the turn's `invoke_agent` span, which carries the prompt and the agent's reply; the session's `trace_id` names its latest turn's trace, and Phoenix groups a session's traces by their `session.id` attribute. Under a turn are an `execute_tool` span for each tool call the agent reports, the MCP SDK's `tools/call` spans for the sessions MCP server and the `[mcp.<name>]` servers (the in-repo servers record each call's arguments and result, and file each call under the agent's tool call that made it: the sandbox's proxy sets every MCP request's `traceparent` header to the innermost open span), and `question sent` / `question answered` spans. A turn woken from within a span links its root to that span: a child session's first turn links to the span in the parent's trace that spawned or messaged it.

Agent processes get the session root as `TRACEPARENT`, and as a `traceparent` header in `ANTHROPIC_CUSTOM_HEADERS` for Claude Code. The model gateway's upstream is `traced` (see [`sandboxes/README.md`](sandboxes/README.md)), so the session's proxy sets a `traceparent` header on every request to it — the span the agent is in now, replacing any the agent sent — and the gateway files its spans in the session's trace whatever the harness's own config does; opencode needs no header of its own.

With `[tracing]` in `settings`, the module gives each `services.bright-registry.mcp.<name>` server the standard `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES`. The movies, linear-triage and jellyfin-mcp servers export the MCP SDK's `tools/call` spans under each request's `traceparent`, so each of their tool calls shows up in the session's trace under the registry's `execute_tool` span for the same call.

The chat API (the registry's client protocol) is documented in [`protocol/README.md`](protocol/README.md).

### opencode

opencode (2.5+) hides MCP tools behind Code Mode by default: the model only sees an `execute` tool and has to write JavaScript to call them. The MCP servers the registry passes over ACP can't opt out per server, so turn Code Mode off in the harness's config, which makes every MCP tool a direct tool:

```nix
harness.opencode.env.OPENCODE_CONFIG_CONTENT = builtins.toJSON {
  # ...
  permission = {
    execute = "deny";
    # Code Mode-only built-ins that become direct tools once it is off.
    "automation_*" = "deny";
    "opencode_*" = "deny";
    "generate_*" = "deny";
    classify = "deny";
  };
};
```

### MCP servers

`services.bright-registry.mcp.<name>` runs an MCP server as a service of its own, `bright-mcp-<name>.service`, with nothing of the registry's: a dynamic user, its own credentials and environment, and `/var/lib/bright-mcp-<name>` as its state directory and `HOME`. systemd starts it on the first request to its socket, `/run/bright-mcp/<name>.sock`, which only the registry (in the `bright-mcp` group) can open. The module also sets `settings.mcp.<name>` to reach it there, and agents reach it through their sandbox's proxy as `mcp-<name>`. Options: `package`; `command`, default `<name>`; `agents`, whether every harness's agents get it; `environment`; `credentials`, secret files by credential name, which the in-repo servers read like the variable of the same name; `path`, packages on its PATH; `serviceConfig`, extra unit settings. A server can serve many sessions at once, statelessly; its tool calls run in parallel.

With `agents = false` a server is not for the registry's agents: the unit and its socket stay, but nothing advertises it, so only a front you point at the socket can reach it. Tailscale Funnel is the least work — `sudo tailscale funnel unix:/run/bright-mcp/<name>.sock` serves the socket itself (Funnel needs the `funnel` node attribute and HTTPS on the tailnet) at the `https://<host>.<tailnet>.ts.net` URL it prints, TLS to the public and plain HTTP to the socket. Whoever learns the URL can reach it, so a server exposed this way authenticates its clients: jellyfin-mcp takes an `MCP_TOKEN` credential and answers 401 unless every request carries it as `Authorization: Bearer`. Claude Desktop connects to the URL's `/mcp` as a custom connector with the token as its API key (Pro and above), or through the `mcp-remote` bridge (`npx -y mcp-remote <url> --header "Authorization: Bearer <token>"`) on any plan.

### Movies

```nix
services.bright-registry.mcp.movies = {
  package = bright-factory.packages.x86_64-linux.movies;
  credentials.TMDB_API_KEY = "/run/secrets/tmdb-api-key";
};
```

The library lives at `/var/lib/bright-mcp-movies/.movies/movies.db`. To move the one the registry kept when the server ran under it, copy it over on the first start:

```nix
services.bright-registry.mcp.movies.serviceConfig.ExecStartPre = "+" + pkgs.writeShellScript "movies-db" ''
  old=/var/lib/bright-registry/.movies/movies.db new=/var/lib/bright-mcp-movies/.movies/movies.db
  if [ -e "$old" ] && [ ! -e "$new" ]; then
    owner=$(stat -L -c %u:%g /var/lib/bright-mcp-movies)
    install -D -m 0600 -o "''${owner%:*}" -g "''${owner#*:}" "$old" "$new"
    chown "$owner" "$(dirname "$new")"
  fi
'';
```

### Todos (linear-triage)

```nix
services.bright-registry.mcp.linear-triage = {
  package = bright-factory.packages.x86_64-linux.linear-triage;
  credentials = {
    LINEAR_CLIENT_ID = "/run/secrets/linear-client-id";
    LINEAR_CLIENT_SECRET = "/run/secrets/linear-client-secret";
  };
};
```

The team's T-shirt estimates must be on; see [`mcp/linear-triage/README.md`](mcp/linear-triage/README.md).

### Web search (web-search)

```nix
services.bright-registry.mcp.web-search = {
  package = bright-factory.packages.x86_64-linux.web-search;
  credentials.BRAVE_SEARCH_API_KEY = "/run/secrets/brave-search-api-key";
};
```

Every harness's agents get the `web-search` MCP server's `web_search` tool through their sandbox proxy; the key stays in the MCP server. The Brave Search API's quota and rate limits are the cap; see [`mcp/web-search/README.md`](mcp/web-search/README.md).

### Music (Jellyfin)

```nix
services.bright-registry.mcp.jellyfin-mcp = {
  package = bright-factory.packages.x86_64-linux.jellyfin-mcp;
  credentials.JELLYFIN_API_KEY = "/run/secrets/jellyfin-api-key";
  environment = {
    JELLYFIN_URL = "http://jellyfin.example:8096";
    JELLYFIN_USER = "me";
    JELLYFIN_MY_LIBRARIES = "Music";
    JELLYFIN_FRIEND_LIBRARIES = "Friend's Music";
  };
};
```

The library names say which albums are mine and which are the friend's; see [`mcp/jellyfin-mcp/README.md`](mcp/jellyfin-mcp/README.md).

Keep Jellyfin's "Save metadata into media folders" (NFO) off for my music library: a linked album's folder is the friend's real folder.

#### Linking albums

`link_album` links the friend's albums into my library with a link command on the media host; see [`mcp/jellyfin-mcp/README.md`](mcp/jellyfin-mcp/README.md#linking). Without `JELLYFIN_LINK_COMMAND` linking is off and the other tools work as before. If the command needs a key file, e.g. an ssh key, pass it as a credential, e.g. `credentials.agent-linker`: the server runs as a dynamic user, so the key reaches it at `/run/credentials/bright-mcp-jellyfin-mcp.service/agent-linker`. Put the command's program (e.g. `pkgs.openssh`) in the server's `path`.

#### For another user

A friend with their own library on the same server gets an instance of their own, as their Jellyfin user, with the two sides mirrored: their library `mine`, yours `theirs`, so they can link your albums into theirs the way you link theirs into yours. The linker on the media host must allow their direction too.

```nix
services.bright-registry.mcp.jellyfin-steve = {
  package = bright-factory.packages.x86_64-linux.jellyfin-mcp;
  agents = false;
  credentials = {
    JELLYFIN_API_KEY = "/run/secrets/jellyfin-steve-api-key";
    MCP_TOKEN = "/run/secrets/jellyfin-steve-mcp-token";
    agent-linker = "/run/secrets/steve-linker-key";
  };
  environment = {
    JELLYFIN_URL = "http://jellyfin.example:8096";
    JELLYFIN_USER = "steve";
    JELLYFIN_MY_LIBRARIES = "stove-music";
    JELLYFIN_FRIEND_LIBRARIES = "Music";
    JELLYFIN_LINK_COMMAND = "ssh -T -i /run/credentials/bright-mcp-jellyfin-steve.service/agent-linker -o BatchMode=yes media-host";
  };
  path = [ pkgs.openssh ];
};
```

Expose it to their Claude Desktop with Funnel — see [MCP servers](#mcp-servers). Keep "Save metadata into media folders" (NFO) off for their library as well: an album they link from yours is your real folder.

### Loops

A loop starts a top-level session (`origin` `loop`) for each event from its source that one of its triggers matches. Loops are kept in the registry's database and come two ways. **Seeded** loops are `[loop.<name>]` entries in the registry config: every start makes the seeded loops exactly those (adding, replacing, and deleting ones no longer configured), and only the config changes them. Other loops are made by agents with the sessions tools `save_loop` and `delete_loop`, each of which waits for my approval; agents cannot change or delete seeded loops. `list_loops`, and `bright-registry loops` as the service user, list them all with a `seeded` flag.

A loop session's conversation is archived when the session closes `done`, so finished loop runs leave the inbox on their own; a session that closes `failed` stays for me to look at. Unarchiving one brings it back; the registry does not re-archive it unless it closes `done` again.

A loop has a `name`, a `source`, a `prompt` (the session's task, followed by the event's fields), `triggers`, and optionally `harness`, `model`, `enabled`, `max_concurrent` and `rerun_when_archived`. Each trigger names an `event` type, may `match` event fields against regexes, and has a `dedup` template over the event's fields (default `{id}`): the loop starts no session for a key it has run before. A session that is archived, whether by me or by its own close, still counts as run, unless the loop has `rerun_when_archived`, which frees the key so the next event for it starts another session. A trigger may also have a `concurrency` template: the loop starts no session while one it started for the same key has a turn running, e.g. `{repo}#{number}` for one session per pull request at a time. A loop's `max_concurrent` caps how many sessions it started have a turn running at once across all keys. An event blocked by either the concurrency template or the cap is not dropped: it waits, and the registry runs it again when a turn ends or the registry starts, by which time it may start; until then it is not marked as run. The first trigger an event matches wins. A loop ignores events from before it was first saved.

The sources are `github` and `linear`. `github` is a GitHub App. It hears of `pull_request.opened`, `pull_request.ready_for_review` and `issue_comment.created` (on open pull requests only) by webhook at `/github/webhook`, and by polling every repository the App is installed on as a backstop; both give an event the same `id`. Events carry `repo`, `installation`, `number`, `title`, `url`, `author`, `association` (GitHub's `author_association`), `body`, and `draft`, `head_sha` and `base` for pull requests or `comment_id` for comments. A loop session's agent gets `GH_TOKEN`, an App token limited to the event's repository that lasts an hour, so `gh` acts as the App's bot. The App's own comments are ignored.

`linear` is a Linear OAuth app. Every `poll_interval` seconds it asks Linear for issues that are in status `status` (default `Todo`), have the label `label` (default `agent-eligible`) and have no open blockers — in the team `team_key` when set, and in every team of the org, whatever their projects, when it is not — and emits an `issue.eligible` event for each with `id` and `identifier` (e.g. `JAC-123`), `title`, `url`, `description`, `state`, `labels`, `project`, `priority`, `estimate`, `due_date`, `created_at`, `updated_at` and `branch_name` (Linear's suggested git branch name). Events are timestamped when polled, so a new loop picks up tickets that were already eligible. Configure it with:

```nix
services.bright-registry.settings.linear = {
  # team_key = "JAC";  # optional: only this team's issues; unset, every team's
  #                    # issues in the org are eligible, whatever their projects
  label = "agent-eligible";
  status = "Todo";
  poll_interval = 300;
};
services.bright-registry.settings.loop.dev-linear =
  builtins.fromTOML (builtins.readFile "${bright-factory}/agents/dev-linear.toml");
```

The source uses the same OAuth app credentials as linear-triage, `LINEAR_CLIENT_ID` and `LINEAR_CLIENT_SECRET`, from the registry's environment or systemd credentials (or `client_id_file` and `client_secret_file` in `[linear]`). [`agents/dev-linear.toml`](agents/dev-linear.toml) is the dev agent loop: it runs the `dev` harness on each eligible ticket, whatever its project and on whichever repository the ticket is about — of the repositories the `dev` harness's GitHub App covers — once per `identifier`, with `max_concurrent = 2` and `rerun_when_archived`, so archiving a ticket's session runs the ticket again (change it there).

To set it up, create a GitHub App with repository permissions Pull requests: read and write, Contents: read, Issues: read and Metadata: read, subscribed to Pull request and Issue comment events, with a webhook URL of `https://<registry>/github/webhook` and a webhook secret, and install it on the repositories to watch. Then:

```nix
services.bright-registry = {
  settings.github = { app_id = 123456; poll_interval = 300; };
  githubAppKeyFile = "/run/secrets/github-app.pem";
  githubWebhookSecretFile = "/run/secrets/github-webhook-secret";
  agentPackages = [ pkgs.gh pkgs.git ];
};
```

Webhooks need `/github/webhook` reachable from GitHub; without that (or without a secret), polling alone runs the loops, up to `poll_interval` late.

The App also gives sessions outside loops a token: a harness with `github_repos = [ "<owner>/<name>", ... ]` gets `GH_TOKEN` for those repositories in each of its sessions. A harness can instead have a GitHub App of its own, `github = { app_id = ...; repos = [ "<owner>/<name>", ... ]; }`, with its key in the credential `github-<harness>-app-key`, as the [dev agent](agents/dev/README.md) does.

[`agents/code-review.toml`](agents/code-review.toml) is the code review loop: it reviews a pull request when it opens or leaves draft, and again on a `/review` comment, for the repository's owner, members and collaborators only. A `/review` that comes while a review of the same pull request is running waits for it and gets its own review once it ends, so a pull request opened and `/review`ed before the registry hears of either can get a second, usually empty, review. It first reacts 👀 to the `/review` comment, or to the pull request when it opens. The bot then posts one review: inline comments on high-confidence, high-risk issues only, an approval when it finds none and can stand behind the change, or nothing. Seed it with `services.bright-registry.settings.loop.code-review = builtins.fromTOML (builtins.readFile "${bright-factory}/agents/code-review.toml");`; the config key names the loop.

Review sessions run unattended, so their harness must not ask for tool approvals: a review that asks stops at `needs-me` until I decide. The agent runs `gh` and `git` in a shell and clones into a fresh directory under `/tmp` (its sandbox's), outside the harness's `cwd`. So the harness must allow shell commands and file access outside its `cwd` without asking. opencode's default policy allows both (its `shell` and `external_directory` [permissions](https://opencode.ai/docs/permissions/)), so leave them free of `ask` rules. For claude-code, run it in a permission mode that doesn't prompt. To keep your own conversations asking, give reviews a harness of their own (`harness = "<name>"` on the loop) configured this way.

### Memory (Graphiti)

Graphiti runs outside this repo as its own HTTP MCP server. An `[mcp.<name>]` in `settings` with a `url` (and optional `headers`) gives agents an HTTP MCP server reached over TCP. Agents decide what to remember, following [`agents/memory.md`](agents/memory.md); the registry's top-level `instructions` opens every new agent session with it:

```nix
services.bright-registry.settings = {
  mcp.graphiti.url = "http://127.0.0.1:8000/mcp";
  instructions = builtins.readFile "${bright-factory}/agents/memory.md";
};
```

`instructions` are sent as the first block of the first prompt of each agent session, before any replayed transcript; a session resumed with `session/load` already has them. A harness's own `instructions` (`harness.<name>.instructions`) follow them, e.g. the [dev agent](agents/dev/README.md)'s.

### Skills

The registry gives agents skills itself, so they work the same whatever agent a harness runs. `skills` (top-level, for every harness) and `harness.<name>.skills` list directories of skills, one per `<name>/SKILL.md` in the [Agent Skills](https://agentskills.io) format: frontmatter with a `name`, which must be the directory's, and a `description`, then the body. After the instructions, each agent session is told its skills' names and descriptions; it reads a skill's body with the sessions tool `load_skill`, so a harness with skills needs the sessions MCP server. The assistant's skills are in [`agents/assistant/skills/`](agents/assistant/skills/):

```nix
services.bright-registry.settings.harness.assistant.skills = [ "${bright-factory}/agents/assistant/skills" ];
```
