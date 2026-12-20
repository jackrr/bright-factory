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

### 2. GitHub App

The dev agent acts as the [loops](../../README.md#loops)' GitHub App: the harness's
`github_repo` gives each of its sessions a `GH_TOKEN` minted by the App for that repository, as
a loop session gets one for its event's. Raise the App's repository permission Contents to read
and write, so it can push branches and set auto-merge, and accept the new permission on its
installation. To let it change `.github/workflows/`, also give it Workflows: read and write.

Its pull requests are the bot's, so:

- GitHub doesn't let the App approve its own pull requests: Jack approves them.
- The code review loop's triggers match only owners, members and collaborators, and the bot is
  none of these: it doesn't review them unless someone comments `/review`.

### 3. Harness

Like `claude-code`, with its own image, the App's token and package registries:

```nix
harness.dev = {
  command = "claude-agent-acp";
  instructions = builtins.readFile "${bright-factory}/agents/dev/dev.md";
  github_repo = "jackrr/bright-factory";
  env = harness.claude-code.env // {
    # the App's bot, from `gh api users/<app-slug>%5Bbot%5D`
    GIT_AUTHOR_NAME = "<app-slug>[bot]";
    GIT_AUTHOR_EMAIL = "<bot-user-id>+<app-slug>[bot]@users.noreply.github.com";
    GIT_COMMITTER_NAME = "<app-slug>[bot]";
    GIT_COMMITTER_EMAIL = "<bot-user-id>+<app-slug>[bot]@users.noreply.github.com";
  };
  sandbox = harness.claude-code.sandbox // {
    image = "localhost/bright-dev:latest";
    allow = github.allow ++ [ "pypi.org" "files.pythonhosted.org" "registry.npmjs.org" ];
    credentials = github.credentials // {
      "uploads.github.com".headers.Authorization = "token {GH_TOKEN}";
    };
    options = [ "--memory=8g" "--pids-limit=4096" ];
  };
};
```

The token lasts an hour and is read when the agent starts, as for loops (see
[Not yet](../../sandboxes/README.md#not-yet)): a session that runs longer loses GitHub access.

The agent works unattended, so run it in a permission mode that doesn't prompt, as for the
[loops](../../README.md#loops): the sandbox is its boundary. Otherwise every command it runs
stops at `needs-me`.

## Verify

1. Ask the assistant for a small change, e.g. a README fix. It spawns a `dev` session.
2. The dev session's `uv sync`, `npm ci` and `npm run e2e` succeed: watch the journal for
   `egress ... refused` lines and grow `allow` from them.
3. A pull request opens on `jackrr/bright-factory`, and its link reaches the assistant's
   conversation.
