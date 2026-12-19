#!/usr/bin/env bash
# A fresh registry whose only harness is the test echo agent; writes a device token to .state/token.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
state=$root/clients/web/e2e/.state
rm -rf "$state"
mkdir -p "$state"
cat >"$state/registry.toml" <<EOF
db = "$state/registry.db"

[harness.echo]
command = "$root/.venv/bin/python"
args = ["$root/registry/tests/echo_agent.py"]
cwd = "$state"
EOF
export BRIGHT_REGISTRY_CONFIG=$state/registry.toml
cd "$root"
uv run bright-registry add-device e2e >"$state/token"
exec uv run bright-registry serve
