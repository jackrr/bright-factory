#!/usr/bin/env bash
# A fresh registry whose only harness is the test echo agent, in a fake podman sandbox;
# writes a device token to .state/token.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
state=$root/clients/web/e2e/.state
rm -rf "$state"
mkdir -p "$state/podman"
# the sandbox's proxy sockets need a short path
sockets=$(mktemp -d /tmp/bright-e2e.XXXXXX)
cat >"$state/podman.sh" <<EOF
#!/bin/sh
FAKE_PODMAN_DIR=$state/podman exec $root/.venv/bin/python $root/registry/tests/fake_podman.py "\$@"
EOF
chmod +x "$state/podman.sh"
cat >"$state/registry.toml" <<EOF
db = "$state/registry.db"
sessions_mcp_url = ""

[sandbox]
podman = "$state/podman.sh"
dir = "$sockets"
ca_dir = "$state/ca"

[harness.echo]
command = "$root/.venv/bin/python"
args = ["$root/registry/tests/echo_agent.py"]
sandbox = { image = "localhost/bright-agent:latest" }
EOF
export BRIGHT_REGISTRY_CONFIG=$state/registry.toml
cd "$root"
uv run bright-registry add-device e2e >"$state/token"
exec uv run bright-registry serve
