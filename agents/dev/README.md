# agents/dev

The dev agent changes Bright Factory itself. Ask the assistant for a feature or fix in any chat
client; it spawns a session of the `dev` harness with the request (see
[`assistant.md`](../assistant/assistant.md)). The dev agent clones the repository in its sandbox,
follows [`AGENTS.md`](../../AGENTS.md), opens a pull request and reports its link back to the
assistant with `send_to_parent`. Its instructions are [`dev.md`](dev.md), given as the harness's
`instructions`.

## Setup on big-guy (nixos-niri)

Following [`sandboxes/README.md`](../../sandboxes/README.md#setup-on-big-guy-nixos-niri), in
`~/nixos-niri/hosts/big-guy/configuration.nix`.

### 1. Image

`lib.devSandboxImage` is `lib.sandboxImage` plus the dev shell's tools and variables (Python, uv,
Node and Playwright's Chromium, at this flake's nixpkgs), so the agent runs tests without
`nix develop`:

```nix
services.bright-registry.sandbox.images.dev = bright-factory.lib.devSandboxImage pkgs {
  packages = [ pkgs.claude-agent-acp pkgs.gh ];
};
```

It is tagged `localhost/bright-dev:latest`.

### 2. GitHub token

Create a fine-grained personal access token for `jackrr/bright-factory` only, with repository
permissions Contents: read and write, Pull requests: read and write, and Metadata: read. Put it in
`bright-registry.env` as `BRIGHT_DEV_GH_TOKEN`. It stays in the registry; the proxy adds it to
the agent's GitHub requests. Pull requests are then opened as Jack, so the code review loop
reviews them.

### 3. Harness

Like `claude-code`, with its own image, GitHub credentials and package registries:

```nix
harness.dev = {
  command = "claude-agent-acp";
  instructions = builtins.readFile "${bright-factory}/agents/dev/dev.md";
  env = harness.claude-code.env // {
    GH_TOKEN = "sandboxed";
    GIT_AUTHOR_NAME = "Bright Factory dev agent";
    GIT_AUTHOR_EMAIL = "dev-agent@bright-factory.invalid";
    GIT_COMMITTER_NAME = "Bright Factory dev agent";
    GIT_COMMITTER_EMAIL = "dev-agent@bright-factory.invalid";
  };
  sandbox = harness.claude-code.sandbox // {
    image = "localhost/bright-dev:latest";
    allow = github.allow ++ [ "pypi.org" "files.pythonhosted.org" "registry.npmjs.org" ];
    credentials = let token = "{BRIGHT_DEV_GH_TOKEN}"; in {
      "api.github.com".headers.Authorization = "token ${token}";
      "uploads.github.com".headers.Authorization = "token ${token}";
      "github.com".basic = { username = "x-access-token"; password = token; };
    };
    options = [ "--memory=8g" "--pids-limit=4096" ];
  };
};
```

The agent works unattended, so run it in a permission mode that doesn't prompt, as for the
[loops](../../README.md#loops): the sandbox is its boundary. Otherwise every command it runs
stops at `needs-me`.

## Verify

1. Ask the assistant for a small change, e.g. a README fix. It spawns a `dev` session.
2. The dev session's `uv sync`, `npm ci` and `npm run e2e` succeed: watch the journal for
   `egress ... refused` lines and grow `allow` from them.
3. A pull request opens on `jackrr/bright-factory`, and its link reaches the assistant's
   conversation.
