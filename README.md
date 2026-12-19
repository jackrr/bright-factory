# bright-factory

One repo for the Bright Factory orchestrator, its protocol, agents, tools and clients. They share one contract and change together.

## Layout

| Path | What lives there |
| --- | --- |
| `protocol/` | The contract: chat API, message parts, sessions-tool schemas. JSON Schema in `protocol/schemas/` is the source of truth; Python and TypeScript types are generated from it. |
| `registry/` | Sessions, mailboxes, routing, ACP client, sessions MCP server, chat API server and notifier. One deployable; the chat API is the registry's client-facing side, kept as its own module. |
| `agents/assistant/` | The assistant's prompt, for an ACP harness (opencode) to run, and the Deep Agents spike's findings. |
| `agents/memory.md` | The instructions every agent session opens with: the memory write policy for the Graphiti MCP server, how to handle tool failures, and how to reply. |
| `mcp/` | MCP servers: movies (watchlist and recommendations), linear-triage (todo capture and triage); jellyfin to come. |
| `sandboxes/` | The sandbox launcher and the manifest format. Per-app `devcontainer.json` files stay in each app's repo; manifests point at them. |
| `clients/tui/` | Terminal chat client. |
| `clients/emacs/` | Emacs chat client. Reads plain JSON; installs from this subdirectory with straight.el. |
| `clients/web/` | Browser chat client (TypeScript). |
| `nix/` | NixOS module and build helpers for the root `flake.nix`. |

## Decisions

- **`protocol/` is the contract.** Schemas are defined once; types are generated for Python and TypeScript.
- **Registry and chat API are one service**, as separate modules.
- **Notifications are server-side.** The registry's notifier sends to ntfy when a conversation becomes `needs-me` or finishes. Clients only receive.
- **Graphiti stays outside**, as its own self-hosted service.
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

The Python packages form one uv workspace (`protocol/python`, `registry`, `mcp/movies`, `mcp/linear-triage`). The browser client builds with npm; see [`clients/web/README.md`](clients/web/README.md).

## Build and deploy

```sh
nix build .#registry
nix build .#movies
nix build .#linear-triage
nix build .#web
nix flake check
```

The flake exports `packages.x86_64-linux.registry`, `packages.x86_64-linux.movies` (the movies MCP server), `packages.x86_64-linux.linear-triage` (the todo MCP server), `packages.x86_64-linux.web` (the browser client) and `nixosModules.default`, which defines `services.bright-registry` (`enable`, `host`, `port`; `webPackage`, the browser client served at `/`, default `packages.web`; default `127.0.0.1:8100`; `settings` for the registry's TOML config, e.g. the ACP harness commands and the ntfy topic, see `registry/src/bright_registry/config.py`; `ntfyTokenFile` for the topic's access token; `agentPackages`, put on the service's PATH for the harness commands and MCP servers, e.g. `pkgs.claude-agent-acp` and `packages.movies`; `environmentFile` for the agents' secrets, e.g. `CLAUDE_CODE_OAUTH_TOKEN`; a variable an `[mcp.<name>]` server takes with `pass_env`, e.g. `TMDB_API_KEY`, is kept from the agents unless their `[harness.<name>]` lists it in its own `pass_env`; `readWritePaths` for directories agents may write besides the state directory, which is also their `HOME` and default `cwd`). `firewallInterfaces` opens the port on the given interfaces; with `host = "0.0.0.0"` and `firewallInterfaces = [ "tailscale0" ]` the chat API is reachable over the tailnet. The module also installs a `bright-registry` admin command that runs the CLI as the service user, e.g. `sudo bright-registry add-device phone`. A host that imports the module deploys a new version by bumping this flake input.

## Tracing

With `[tracing]` in the registry config (`endpoint`, an OTLP/HTTP traces URL such as Phoenix's; `project`, the Phoenix project, default `bright-factory`; `ui_url`, the Phoenix UI's base URL, which clients link each session's trace to), the registry sends OTel spans using the GenAI semantic conventions. Each session is one trace, whose id is the session's `trace_id`; its root is a `create_agent` span. Under it are `session woken` spans, one `invoke_agent` span per turn (with the prompt and the agent's reply), an `execute_tool` span for each tool call the agent reports, the MCP SDK's `tools/call` spans for the sessions MCP server and stdio MCP servers (the movies server records each call's arguments and result, and files each call under the agent's tool call that made it: the registry keeps the innermost open span's traceparent in the file named by `BRIGHT_TRACEPARENT_FILE`), and `question sent` / `question answered` spans. A child session's root and its `session woken` spans link back to the span in the parent's trace that spawned or messaged it.

Agent processes get the session root as `TRACEPARENT`, and as a `traceparent` header in `ANTHROPIC_CUSTOM_HEADERS` for Claude Code, so the model gateway can file its spans in the session's trace. For opencode, set the header in its provider config: `"options": { "headers": { "traceparent": "{env:TRACEPARENT}" } }`.

Stdio MCP servers (`[mcp.<name>]`) also get the session root as `TRACEPARENT`, and, with `[tracing]`, the standard `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES`. The movies and linear-triage servers export the MCP SDK's `tools/call` spans under it, so each of its tool calls shows up in the session's trace beside the registry's `execute_tool` span for the same call.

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

### Movies MCP server

To give agents the movies tools, add `packages.movies` to `agentPackages`, put `TMDB_API_KEY=...` in `environmentFile`, and set:

```nix
services.bright-registry.settings.mcp.movies = {
  command = "movies";
  pass_env = [ "TMDB_API_KEY" ];
};
```

The library lives at `/var/lib/bright-registry/.movies/movies.db` (the agents' `HOME` is the state directory).

### Todos (linear-triage)

To give agents todo capture and triage in Linear, add `packages.linear-triage` to `agentPackages`, put the Linear OAuth app's `LINEAR_CLIENT_ID=...` and `LINEAR_CLIENT_SECRET=...` in `environmentFile`, and set:

```nix
services.bright-registry.settings.mcp.linear-triage = {
  command = "linear-triage";
  pass_env = [ "LINEAR_CLIENT_ID" "LINEAR_CLIENT_SECRET" ];
};
```

The team's T-shirt estimates must be on; see [`mcp/linear-triage/README.md`](mcp/linear-triage/README.md).

### Memory (Graphiti)

Graphiti runs outside this repo as its own HTTP MCP server. An `[mcp.<name>]` with `url` (and optional `headers`) instead of `command` gives agents an HTTP MCP server. Agents decide what to remember, following [`agents/memory.md`](agents/memory.md); the registry's top-level `instructions` opens every new agent session with it:

```nix
services.bright-registry.settings = {
  mcp.graphiti.url = "http://127.0.0.1:8000/mcp";
  instructions = builtins.readFile "${bright-factory}/agents/memory.md";
};
```

`instructions` are sent as the first block of the first prompt of each agent session, before any replayed transcript; a session resumed with `session/load` already has them.
