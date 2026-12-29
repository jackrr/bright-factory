# sandboxes

Every session of a harness with `[harness.<name>.sandbox]` runs in a podman container of its own. The container has no network and no secrets. Its only way out is the session's egress proxy in the registry, which allows what the harness's policy names and adds credentials on the way out.

- **Filesystem:** the container's own, made from the harness's image. It lasts as long as the session and is removed when the session closes. Nothing of the host or of other sessions is mounted, apart from the session's own proxy socket. Each container runs in a user namespace of its own (`--userns=auto`), so its files belong to host uids no other container shares.
- **Network:** `--network none`. The container's main process (socat) forwards `127.0.0.1:3128` to the proxy's unix socket. The socket sits in a directory with a random name under `/run/bright-sandboxes/sessions`, bind-mounted at `/run/bright`. That name is the only thing that guards the socket, and only the container knows it. Agents get `HTTP(S)_PROXY=http://127.0.0.1:3128`. A tool that ignores the proxy can't reach anything.
- **Secrets:** none enter the sandbox. The session's own variables (e.g. a loop's `GH_TOKEN`) are set to `sandboxed`. The proxy swaps in the real values, read from the registry's environment and the session's.
- **ACP:** the registry starts the agent with `podman exec -i`, so ACP stays on stdio. After a registry restart, the agent is started again in the same container, and `session/load` finds its session on the container's disk. If the container is gone (removed, or reaped later), the transcript is replayed into a fresh session.

Code: `registry/src/bright_registry/sandbox.py` (containers) and `egress.py` (the proxy). Images: `nix/sandbox-image.nix`, exported as `lib.sandboxImage`.

## The egress proxy

One per session, served by the registry on `<dir>/<session>/egress.sock`. It handles three kinds of request:

| Request | What happens |
| --- | --- |
| `http://127.0.0.1:3128/<name>/<path>` | **Upstream:** sent to the upstream's `url` plus `<path>`, with its `headers` set, over TCP or its unix `socket`. For services on the host: the model gateway, OTLP intake, MCP servers. `paths` limits the path prefixes allowed, and `models` limits the request body's `model` (globs). An upstream that adds a powerful key needs both. A `traced` one also gets the session's current `traceparent` header, as MCP requests do. |
| HTTPS to a host in `credentials` | **Intercepted:** TLS is terminated with a certificate from the registry's sandbox CA, the host's headers are set, and the request goes on over real TLS. |
| Anything to a host in `allow` | **Tunneled** untouched. An entry covers port 443 (or 80 for plain HTTP) unless it names a port, e.g. `"10.0.0.0/8:5432"`. A domain resolving to a loopback, private or link-local address is refused unless an IP or CIDR in `allow` covers it. |

Everything else gets a 403, logged as `egress <session> refused: ...` in the registry's journal. That log is how to grow an allowlist.

The registry hands MCP servers to sandboxed agents through the proxy automatically. The sessions server becomes `http://127.0.0.1:3128/mcp-sessions`, with its bearer token added by the proxy. `[mcp.*]` servers become `mcp-<name>`, with their `headers` and `socket` kept out of the sandbox. Each is limited to its URL's path. The proxy sets each MCP request's `traceparent` header to the span the agent is in, its open tool call or else its turn, replacing any the agent sent. A `traced` upstream gets the same, so the model gateway files its spans under the session's trace whatever the harness's own config does.

With a `[tracing]` config, every session's policy also gets a `phoenix` upstream — the OTLP endpoint's origin, since the trace backend serves its UI and API on the port the registry sends spans to — so an agent can fetch and debug its own session's traces through it, e.g. `curl http://127.0.0.1:3128/phoenix/`. A harness that configures an `upstream.phoenix` of its own keeps it.

Header values are templates: `{NAME}` is the registry's or the session's variable. A header whose variable is unset is left out. The CA lives in the registry's state directory (`sandbox-ca/`). Each new container gets it at `/etc/bright-ca.pem`, alongside the public roots, and `SSL_CERT_FILE`, `NODE_EXTRA_CA_CERTS`, `GIT_SSL_CAINFO`, `CURL_CA_BUNDLE` and `REQUESTS_CA_BUNDLE` point there.

## Images

`lib.sandboxImage pkgs { name ? "bright-agent"; tag ? "latest"; packages; }` builds a streamed image with a base toolset (bash, coreutils, git, curl, ripgrep, socat, CA certificates) plus `packages`. It has an `agent` user (uid 1000) whose home, `/home/agent`, is the agent's default cwd. The image root exposes `/lib64` as a symlink to `/lib`, so an image that links `pkgs.glibc` in through `packages` can also run prebuilt, non-Nix binaries — `workerd`, from npm, for one. A session's filesystem starts from the image, so put what every session would otherwise install into `packages`, or build a richer image. When devcontainer manifests come, they only need to produce an image and a harness's `sandbox` settings.

The module loads `services.bright-registry.sandbox.images` into the sandbox podman at boot and whenever they change. Re-tagging `latest` affects new sessions only: running sessions keep the image they started from.

## Setup on big-guy (nixos-niri)

All of the following goes in `~/nixos-niri/hosts/big-guy/configuration.nix`.

### 1. Enable sandboxes and load the image

```nix
services.bright-registry.sandbox = {
  enable = true;
  images.agent = bright-factory.lib.sandboxImage pkgs {
    packages = [ pkgs.claude-agent-acp pkgs.opencode pkgs.gh ];
  };
};
```

This creates the `bright-sandbox` system user, with a subuid range for 256 concurrent sandboxes, and its rootless podman API service at `/run/bright-sandbox/podman.sock`. The API service runs in the user's own systemd session (`linger = true` plus a `Delegate` drop-in for `user@.service`), which is what lets rootless podman create container cgroups through the session's systemd instead of falling back to cgroupfs. It also loads the images and points the registry's `[sandbox]` at that service. The registry joins the `bright-sandbox` group to reach the API socket. The module refuses a harness without `sandbox`. The service is started with `KillMode=process`, so restarting it leaves containers running.

`agentPackages` now only needs what host-side MCP servers run: `packages.movies`, `packages.linear-triage` and `packages.jellyfin-mcp`. The agent commands, `gh` and `git` move into the image.

### 2. LiteLLM: a Claude deployment billed to the subscription

Claude Code reaches Anthropic through the gateway. The gateway forwards the subscription OAuth token, which the proxy adds, so Claude Code stays on subscription billing. This needs LiteLLM ≥ 1.81.14 and no database: the proxy authenticates with the master key.

Give Claude Code's model names a deployment with **no `api_key`**. A request missing the OAuth token then fails, rather than falling back to per-use billing:

```nix
services.litellm.settings.model_list = [
  # ... ollama models, anthropic/*, smart ...
  {
    model_name = "claude-*";
    litellm_params.model = "anthropic/claude-*";
  }
];
```

Keep `anthropic/*` and `smart` (API key) for opencode. Anthropic doesn't allow subscription tokens in third-party clients.

### 3. Harnesses

Every harness gets a `sandbox`. Shared parts:

```nix
let
  gatewayUpstream = headers: { url = "http://127.0.0.1:4000"; inherit headers; };
  github = {
    allow = [ "codeload.github.com" "objects.githubusercontent.com" "*.githubusercontent.com" ];
    credentials = {
      "api.github.com".headers.Authorization = "token {GH_TOKEN}";
      "github.com".basic = { username = "x-access-token"; password = "{GH_TOKEN}"; };
    };
  };
in
```

Claude Code: model calls and its own OTel spans go through upstreams. The OAuth token and the master key never enter the sandbox. `paths` keeps the agent off LiteLLM's admin routes, which the master key would otherwise open to it. `models` keeps it on the subscription deployment.

```nix
harness.claude-code = {
  command = "claude-agent-acp";
  env = import ../../home/jack/claude/tracing-env.nix // {
    ANTHROPIC_BASE_URL = "http://127.0.0.1:3128/gateway";
    CLAUDE_CODE_OAUTH_TOKEN = "sandboxed";
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = "1";
    OTEL_EXPORTER_OTLP_ENDPOINT = "http://127.0.0.1:3128/otel";
    OTEL_RESOURCE_ATTRIBUTES = "openinference.project.name=bright-factory";
  };
  sandbox = {
    image = "localhost/bright-agent:latest";
    inherit (github) allow credentials;
    upstream.gateway = gatewayUpstream {
      Authorization = "Bearer {CLAUDE_CODE_OAUTH_TOKEN}";
      x-litellm-api-key = "Bearer {LITELLM_MASTER_KEY}";
    } // {
      paths = [ "/v1/messages" ];
      models = [ "claude-*" ];
      traced = true;
    };
    upstream.otel = { url = "http://127.0.0.1:6007"; paths = [ "/v1/traces" "/v1/metrics" "/v1/logs" ]; };
  };
};
```

opencode and the assistant: point the provider at the upstream and leave the key and the traceparent to the proxy:

```nix
opencodeConfig.provider.gateway.options = {
  baseURL = "http://127.0.0.1:3128/gateway/v1";
  apiKey = "sandboxed";
};

harness.opencode = {
  command = "opencode";
  args = [ "acp" ];
  env.OPENCODE_CONFIG_CONTENT = builtins.toJSON opencodeConfig;
  sandbox = {
    image = "localhost/bright-agent:latest";
    allow = github.allow ++ [ "models.dev" ];
    inherit (github) credentials;
    upstream.gateway = gatewayUpstream { Authorization = "Bearer {LITELLM_MASTER_KEY}"; } // {
      paths = [ "/v1/chat/completions" "/v1/models" ];
      models = builtins.attrNames opencodeConfig.provider.gateway.models;
      traced = true;
    };
  };
};
```

The `assistant` harness takes the same `sandbox` as `opencode`.

The code review loop needs nothing new. Its session's `GH_TOKEN` becomes a placeholder, and the `github.com` and `api.github.com` credentials put the real one on `gh`'s and `git`'s requests. It clones into the container's `/tmp`.

### 4. Secrets

`bright-registry.env` keeps `CLAUDE_CODE_OAUTH_TOKEN`, `LITELLM_MASTER_KEY`, `TMDB_API_KEY` and the Linear credentials. They stay in the registry's environment, where the proxy and the host-side MCP servers read them. No sandbox sees them.

## Verify on big-guy

Each of these is checked here only against stand-ins (unit tests, a fake podman). Check them for real after deploying:

1. **The container starts:** `sudo -u bright-sandbox podman --url unix:///run/bright-sandbox/podman.sock ps` lists `bright-<session>` after a turn, and the session's systemd shows no `cgroupfs` warnings (`journalctl --user -M bright-sandbox@`). `--init` needs podman's `catatonit`, which NixOS's podman module configures. `--userns=auto` needs the subuid range in `/etc/subuid`, and socat as container root must be able to connect to the socket (mode 0666, in 0711 directories).
2. **Claude Code on the subscription:** a claude-code session answers. In LiteLLM's logs its requests show `used_client_oauth_token`. Check the `claude-*` wildcard matches Claude Code's model names, and that with the OAuth header removed the request fails rather than using the API key.
3. **Claude Code's other traffic:** watch for `egress ... refused` lines. If it needs `api.anthropic.com` directly (e.g. OAuth profile), add `credentials."api.anthropic.com".headers.Authorization = "Bearer {CLAUDE_CODE_OAUTH_TOKEN}"`.
4. **MCP over the proxy:** the sessions, graphiti, movies and linear-triage tools work from both claude-code and opencode, so each client honours the proxy variables for plain HTTP. Node needs `NODE_USE_ENV_PROXY=1`, which the registry sets.
5. **The code review loop:** a `/review` comment gets a review, so `gh` and `git clone` accept the intercepted TLS and the injected credentials.
6. **Isolation:** from a sandboxed shell tool, `curl https://example.com` is refused, `ls /var/lib/bright-registry` fails, and `env` shows no secrets.
7. **Restarts:** after `systemctl restart bright-registry`, an existing session carries on in the same container (`session/load`), with its files intact.

## Not yet

- **Reaping stale sessions.** Closing a session removes its sandbox. Removing the sandbox of an idle session (a `podman rm` plus the socket directory) is all a reaper has to do. Its next turn starts a fresh sandbox and replays the transcript.
- **Refreshing `GH_TOKEN`** for loop sessions longer than an hour. As before, it is read when the agent starts.
- **Resource limits.** Pass them per harness with `options`, e.g. `[ "--memory=4g" "--pids-limit=512" ]`. `options` are trusted config: `--network host` or a host mount would undo the isolation.
- **Non-HTTP egress.** For example, git over ssh: use HTTPS remotes.
