import json
import os
import sys
import tempfile
from pathlib import Path

import pytest
from acp.schema import HttpHeader, HttpMcpServer, McpServerStdio
from bright_protocol import TextPart
from test_acp import ECHO_AGENT, replies

from bright_registry.acp import AcpHarness
from bright_registry.egress import CA, Upstream
from bright_registry.registry import ME, Registry
from bright_registry.sandbox import Credential, Podman, Sandbox, SandboxSpec, fill
from bright_registry.store import Store

pytestmark = pytest.mark.anyio

FAKE_PODMAN = Path(__file__).parent / "fake_podman.py"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def podman(tmp_path, monkeypatch):
    state = tmp_path / "podman"
    state.mkdir()
    monkeypatch.setenv("FAKE_PODMAN_DIR", str(state))
    command = tmp_path / "podman.sh"
    command.write_text(f'#!/bin/sh\nFAKE_PODMAN_DIR={state} exec {sys.executable} {FAKE_PODMAN} "$@"\n')
    command.chmod(0o755)
    with tempfile.TemporaryDirectory(prefix="sb", dir="/tmp") as sockets:
        ca = CA(tmp_path / "ca")
        yield Podman(dir=Path(sockets), ca=ca, command=str(command), url="unix:///podman.sock")
        ca.close()


def calls() -> list[list[str]]:
    lines = (Path(os.environ["FAKE_PODMAN_DIR"]) / "calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def socket_dir(podman: Podman) -> Path:
    [d] = podman.dir.iterdir()
    return d


def sandboxed(podman: Podman) -> AcpHarness:
    spec = SandboxSpec(
        image="localhost/bright-agent:latest",
        upstreams={"gateway": Upstream("http://127.0.0.1:4000", {"Authorization": "Bearer {MODEL_TOKEN}"})},
    )
    return AcpHarness(
        command=sys.executable,
        args=[ECHO_AGENT],
        env={"OPENCODE_CONFIG_CONTENT": "{}"},
        sessions_mcp_url="http://127.0.0.1:8100/mcp",
        mcp_servers=[McpServerStdio(name="movies", command="movies", args=[], env=[])],
        sandbox=Sandbox(spec, podman),
    )


async def test_runs_each_session_in_a_sandbox_of_its_own(podman, monkeypatch, tmp_path):
    monkeypatch.setenv("MODEL_TOKEN", "secret")
    db = tmp_path / "registry.db"
    registry = Registry(Store(db), {"echo": sandboxed(podman)})
    s = registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="env MODEL_TOKEN")])
    await registry.idle()
    registry.send(ME, s.id, [TextPart(type="text", text="env HTTPS_PROXY")])
    await registry.idle()
    sockets = socket_dir(podman)
    assert (sockets / "egress.sock").exists()
    assert sockets.stat().st_mode & 0o777 == 0o711 and len(sockets.name) >= 32
    await registry.shutdown()

    assert not (sockets / "egress.sock").exists()
    servers = "[movies:socat,sessions:http://127.0.0.1:3128/mcp-sessions]"
    assert replies(registry, s.id) == [f"{servers} ", f"{servers} http://127.0.0.1:3128"]
    [create] = [c for c in calls() if c[0] == "create"]
    assert create[:3] == ["create", "--name", f"bright-{s.id}"]
    assert "--network" in create and create[create.index("--network") + 1] == "none"
    assert create[create.index("--userns") + 1] == "auto:size=65536"
    assert f"type=bind,src={sockets},dst=/run/bright" in create
    assert "localhost/bright-agent:latest" in create
    assert ["cp", str(sockets / "ca.pem"), f"bright-{s.id}:/etc/bright-ca.pem"] in calls()

    restarted = Registry(Store(db), {"echo": sandboxed(podman)})
    restarted.send(ME, s.id, [TextPart(type="text", text="again")])
    await restarted.idle()
    assert [c[0] for c in calls()].count("create") == 1
    assert socket_dir(podman) == sockets
    restarted.close(ME, s.id)
    await restarted.idle()
    await restarted.shutdown()

    assert replies(restarted, s.id)[-1].endswith(" / again")
    assert calls()[-1] == ["rm", "--force", "--time", "5", f"bright-{s.id}"]
    assert not sockets.exists()


async def test_ca_is_readable_by_the_sandbox_user_under_a_strict_umask(podman):
    old = os.umask(0o077)
    try:
        registry = Registry(Store(), {"echo": sandboxed(podman)})
        registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="hi")])
        await registry.idle()
        await registry.shutdown()
    finally:
        os.umask(old)

    assert (Path(os.environ["FAKE_PODMAN_DIR"]) / "cp-mode").read_text() == "0o644"


async def test_session_variables_become_placeholders(podman):
    harness = sandboxed(podman)
    registry = Registry(Store(), {"echo": harness})

    async def session_env(session):
        return {"GH_TOKEN": "ghs_real"}

    registry.session_env = session_env
    s = registry.create_session(ME, harness="echo", task=[TextPart(type="text", text="env GH_TOKEN")])
    await registry.idle()
    await registry.shutdown()

    assert replies(registry, s.id)[-1].endswith("] sandboxed")


def test_policy_fills_credentials_and_hides_mcp_secrets(podman):
    spec = SandboxSpec(
        image="i",
        credentials={
            "api.github.com": Credential({"Authorization": "token {GH_TOKEN}"}),
            "github.com": Credential(basic=("x-access-token", "{GH_TOKEN}")),
            "api.anthropic.com": Credential({"Authorization": "Bearer {MISSING}"}),
        },
    )
    servers = [
        HttpMcpServer(type="http", name="graphiti", url="http://127.0.0.1:8000/mcp", headers=[HttpHeader(name="X-Key", value="k")]),
        McpServerStdio(name="movies", command="movies", args=["--x"], env=[]),
    ]
    policy, visible = Sandbox(spec, podman).policy(servers, {"GH_TOKEN": "t"})

    assert policy.credentials["api.github.com"] == {"Authorization": "token t"}
    assert policy.credentials["github.com"] == {"Authorization": "Basic eC1hY2Nlc3MtdG9rZW46dA=="}
    assert policy.credentials["api.anthropic.com"] == {}
    assert policy.upstreams["mcp-graphiti"] == Upstream("http://127.0.0.1:8000/mcp", {"X-Key": "k"}, ["/mcp"])
    assert policy.stdio["movies"].args == ["--x"]
    assert visible[0].url == "http://127.0.0.1:3128/mcp-graphiti" and visible[0].headers == []
    assert visible[1].command == "socat"
    assert visible[1].args == ["STDIO", "PROXY:127.0.0.1:movies.stdio.bright:1,proxyport=3128"]


def test_fill():
    assert fill("Bearer {A}", {"A": "x"}) == "Bearer x"
    assert fill("Bearer {A}", {}) is None
    assert fill("plain", {}) == "plain"
