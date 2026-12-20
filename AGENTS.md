# Agents

## Dev shell in the sandbox

`nix develop` fails in the agent sandbox with `parsing .gitmodules file ... Permission denied`: the sandbox mounts an unreadable placeholder `.gitmodules`, and Nix reads it when it fetches the repo as a git flake. Enter the shell from a copy of the flake files instead:

```sh
src=$TMPDIR/flake-src; rm -rf $src; mkdir -p $src
cp -r flake.nix flake.lock nix $src
nix develop $src -c <command>
```

`~/.npm` is read-only there, so give npm a cache under `$TMPDIR`.

## Web end-to-end tests

They run in the sandbox. Run them after any change to `clients/web/`:

```sh
nix develop $src -c sh -c 'uv sync && cd clients/web && npm ci --cache $TMPDIR/npm-cache && npm run e2e'
```

Screenshots land in `clients/web/e2e/screenshots/`; read them to see the UI. See [`clients/web/README.md`](clients/web/README.md#end-to-end-tests).
