# agents/dev

The dev agent changes Bright Factory and the wedding app (`jackrr/wedding`), each in its own
repository. Ask the assistant for a feature or fix in any chat client; it spawns a session of the
`dev` harness with the request and the repository (see [`assistant.md`](../assistant/assistant.md)).
The dev agent clones the repository in its sandbox, follows its `AGENTS.md`, opens a pull request
and reports its link back to the assistant with `send_to_parent`. Its instructions are
[`dev.md`](dev.md), given as the harness's `instructions`.

## Setup on big-guy (nixos-niri)

Following [`sandboxes/README.md`](../../sandboxes/README.md#setup-on-big-guy-nixos-niri), in
`~/nixos-niri/hosts/big-guy/configuration.nix`.

### 1. Image

`lib.devSandboxImage` is `lib.sandboxImage` plus the dev shell's tools and variables (Python, uv,
Node and Playwright's Chromium, at this flake's nixpkgs), so the agent runs tests without
`nix develop`:

```nix
services.bright-registry.sandbox.images.dev = bright-factory.lib.devSandboxImage pkgs {
  packages = [ pkgs.opencode pkgs.gh ];
};
```

It is tagged `localhost/bright-dev:latest`.

The image also carries glibc, with the image root's `/lib64` linked to `/lib`, so prebuilt,
non-Nix binaries from npm run: `workerd`, which `@cloudflare/vite-plugin` spawns to prerender
an Astro site, fails with `spawn ... ENOENT` without it.

Playwright's Chromium is baked in at the revision of this flake's nixpkgs' `playwright-driver`
(chromium-1255, which `@playwright/test` 1.65.x uses), and `PLAYWRIGHT_BROWSERS_PATH` points
there, so a repo pinned to that Playwright version runs its browser tests as they are. One
pinned to another version needs `npx playwright install`, which wants `cdn.playwright.dev` in
the harness's `allow` (a line in the nixos-niri config).

### 2. GitHub App

The dev agent acts as a GitHub App of its own, not the [loops](../../README.md#loops)', so the
code review loop's App can review and approve its pull requests. Create one with repository
permissions Contents: read and write, Pull requests: read and write and Metadata: read (and
Workflows: read and write to let it change `.github/workflows/`), with its webhook off. Install it
on the repositories the agent works on (`jackrr/bright-factory`, `jackrr/wedding` and
`jackrr/moto-ai-button-intercept`), and
generate a private key. The harness's `github` gives each of its sessions a `GH_TOKEN` minted by
this App for its allowed repositories; pass the key to the registry as the credential
`github-<harness>-app-key`:

```nix
systemd.services.bright-registry.serviceConfig.LoadCredential = [
  "github-dev-app-key:/run/secrets/github-dev-app.pem"
];
```

Its pull requests are its bot's, and the code review loop's triggers match only owners, members
and collaborators. Add triggers for the bot to the loop:

```nix
{ event = "pull_request.opened"; match = { author = "^<app-slug>\\[bot\\]$"; draft = "^false$"; }; dedup = "{repo}#{number}"; }
{ event = "issue_comment.created"; match = { author = "^<app-slug>\\[bot\\]$"; body = "^/review\\b"; }; }
```

The agent comments `/review` after it pushes to an open pull request. With the branch ruleset's
"Dismiss stale pull request approvals when new commits are pushed" on, that review's approval is
what lets the new commits merge.

### 3. Harness

Like `opencode`, with its own image, the App's token and package registries, on the
gateway's `local-fast` model:

```nix
harness.dev = {
  command = "opencode";
  args = [ "acp" ];
  instructions = builtins.readFile "${bright-factory}/agents/dev/dev.md";
  github = { app_id = <app-id>; repos = [ "jackrr/bright-factory" "jackrr/wedding" "jackrr/moto-ai-button-intercept" ]; };
  env = harness.opencode.env // {
    # the gateway provider config must list local-fast, which also limits what the
    # sandbox's gateway upstream lets the agent call
    OPENCODE_MODEL = "gateway/local-fast";
    # the App's bot, from `gh api users/<app-slug>%5Bbot%5D`
    GIT_AUTHOR_NAME = "<app-slug>[bot]";
    GIT_AUTHOR_EMAIL = "<bot-user-id>+<app-slug>[bot]@users.noreply.github.com";
    GIT_COMMITTER_NAME = "<app-slug>[bot]";
    GIT_COMMITTER_EMAIL = "<bot-user-id>+<app-slug>[bot]@users.noreply.github.com";
  };
  sandbox = harness.opencode.sandbox // {
    image = "localhost/bright-dev:latest";
    allow = github.allow ++ [
      "pypi.org"
      "files.pythonhosted.org"
      "registry.npmjs.org"
      "immich.jackratner.com"
    ];
    credentials = github.credentials // {
      "uploads.github.com".headers.Authorization = "token {GH_TOKEN}";
    };
    options = [ "--memory=8g" "--pids-limit=4096" ];
  };
};
```

The token lasts an hour and is read when the agent starts, as for loops (see
[Not yet](../../sandboxes/README.md#not-yet)): a session that runs longer loses GitHub access.

The agent works unattended. opencode's default permission policy lets it run shell commands
and touch files outside its `cwd` without prompting, so it needs no permission mode; the
sandbox is its boundary. Inheriting `harness.opencode.env` also keeps Code Mode off, so the
sessions, Linear and GitHub tools reach the model directly.

## Loop on Linear tickets

[`dev-linear.toml`](../dev-linear.toml) seeds a loop that starts a session of the `dev`
harness for each unblocked Linear issue in Todo status labelled `agent-eligible`, whatever
its project. The `[linear]` source polls every `poll_interval` seconds; see the root
[`README.md`](../../README.md#loops). The agent works on whichever repository the ticket is
about, of the repositories the harness's GitHub App covers (`github.repos` above); a ticket
that names no repository, or one it cannot access, the agent stops on rather than guessing.
The loop's `max_concurrent` (2 by default) caps how many dev sessions run at once; change it
in the loop config, e.g. in `~/nixos-niri/hosts/big-guy/configuration.nix`:

```nix
services.bright-registry.settings = {
  # team_key = "JAC";  # optional: restrict to one team; unset, every team's
  #                    # issues in the org are eligible, whatever their projects
  linear = { label = "agent-eligible"; status = "Todo"; };
  loop.dev-linear =
    builtins.fromTOML (builtins.readFile "${bright-factory}/agents/dev-linear.toml");
};
```

The registry needs the Linear OAuth app credentials as `LINEAR_CLIENT_ID` and
`LINEAR_CLIENT_SECRET` in its environment (already in `bright-registry.env` for
linear-triage) or as systemd credentials. On taking a ticket the dev agent calls
`start_todo` to delegate it to the Linear app and move it to In Progress, branches using
Linear's suggested branch name, and puts `Fixes <identifier>` in the pull request
description so Linear closes the ticket on merge. Loop sessions have no parent, so the dev
agent posts its pull request with `share_link` rather than `send_to_parent`.

## Verify

1. Ask the assistant for a small change, e.g. a README fix. It spawns a `dev` session.
2. The dev session's `uv sync`, `npm ci` and `npm run e2e` succeed: watch the journal for
   `egress ... refused` lines and grow `allow` from them.
3. A pull request opens on `jackrr/bright-factory`, and its link reaches the assistant's
   conversation.
