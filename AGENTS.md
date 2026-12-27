# Agents

Whenever you're given a task you should complete it and open a PR, unless I tell you otherwise.

## Dev shell in the sandbox

`nix develop` fails in the agent sandbox with `parsing .gitmodules file ... Permission denied`: the sandbox mounts an unreadable placeholder `.gitmodules`, and Nix reads it when it fetches the repo as a git flake. Enter the shell from a copy of the flake files instead:

```sh
src=$TMPDIR/flake-src; rm -rf $src; mkdir -p $src
cp -r flake.nix flake.lock nix $src
nix develop $src -c <command>
```

`~/.npm` is read-only there, so give npm a cache under `$TMPDIR`.

In the dev agent's podman sandbox ([`agents/dev/`](agents/dev/README.md)) the dev shell's tools and variables are already set: run the commands below without `nix develop`.

## Web end-to-end tests

They run in the sandbox. Run them after any change to `clients/web/`:

```sh
nix develop $src -c sh -c 'uv sync && cd clients/web && npm ci --cache $TMPDIR/npm-cache && npm run e2e'
```

Screenshots land in `clients/web/e2e/screenshots/`; read them to see the UI. See [`clients/web/README.md`](clients/web/README.md#end-to-end-tests).

## Auto-merge

Right after opening a pull request, set it to squash-merge once checks pass: `gh pr merge <n> --auto --squash`.

## Screenshots in pull requests

A pull request that changes what the UI looks like shows it: its description embeds e2e screenshots of every changed view, phone and desktop. If no spec reaches a changed view, add a `shot` for it. The screenshots folder is gitignored, so upload them with `gh pr edit --attach` (or `gh pr create --attach`) rather than committing them:

```sh
gh pr edit <n> --body-file $TMPDIR/pr/body.md --attach $TMPDIR/pr/sidebar.png --attach ...
```

`--attach` rewrites markdown references such as `![Sidebar on desktop](./sidebar.png)` in the body to the uploaded asset, resolving paths from the body file's folder. It leaves HTML `<img>` tags alone. When you start from the current body, `gh pr view <n> --json body -q .body` also prints a `gh event listen` hint to stdout, so remove it before you edit.
