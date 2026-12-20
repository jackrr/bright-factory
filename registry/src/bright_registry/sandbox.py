"""A session's sandbox: a podman container made from its harness's image, kept for the
session's life, with no network but the session's egress proxy (see egress.py).

The container's main process forwards LISTEN to the proxy's socket, in a directory with
an unguessable name bind-mounted at SOCKET_DIR. The agent runs in it with
`podman exec -i`, so ACP keeps to stdio.
"""

import asyncio
import base64
import logging
import os
import re
import secrets
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from acp.schema import HttpMcpServer, McpServerStdio

from bright_registry.egress import (
    CA,
    LISTEN,
    LISTEN_HOST,
    LISTEN_PORT,
    STDIO_SUFFIX,
    Egress,
    Policy,
    StdioServer,
    Upstream,
)

log = logging.getLogger(__name__)

PLACEHOLDER = "sandboxed"
"""What a secret variable holds inside the sandbox: the proxy sets the real value."""
CA_PATH = "/etc/bright-ca.pem"
SOCKET_DIR = "/run/bright"
SOCKET = "egress.sock"


@dataclass
class Credential:
    """Headers set on HTTPS requests to one host. Values may name variables of the
    registry's or the session's environment as {NAME}; a header whose variable is
    unset is left out."""

    headers: Mapping[str, str] = field(default_factory=dict)
    basic: tuple[str, str] | None = None
    """(username, password) for an Authorization: Basic header, e.g. for git."""

    def fill(self, env: Mapping[str, str]) -> dict[str, str]:
        headers = fill_headers(self.headers, env)
        if self.basic:
            user, password = (fill(v, env) for v in self.basic)
            if user is not None and password is not None:
                token = base64.b64encode(f"{user}:{password}".encode()).decode()
                headers["Authorization"] = f"Basic {token}"
        return headers


@dataclass
class SandboxSpec:
    """What a harness's sandboxes are made of and may reach."""

    image: str
    cwd: str = "/home/agent"
    user: str = "agent"
    allow: Sequence[str] = ()
    """Domains, *.suffixes, IPs and CIDRs the sandbox may reach directly, each with an
    optional :port (default 443, or 80 for plain HTTP)."""
    upstreams: Mapping[str, Upstream] = field(default_factory=dict)
    """Reached at http://LISTEN/<name>; header values are templates, as in Credential."""
    credentials: Mapping[str, Credential] = field(default_factory=dict)
    options: Sequence[str] = ()
    """Extra `podman create` options, e.g. --memory=4g. Trusted: they can undo the
    isolation."""


@dataclass
class Podman:
    """Runs sandboxes as containers, each in a user namespace of its own."""

    dir: Path
    """Where each session's proxy socket lives, in a directory of its own."""
    ca: CA
    command: str = "podman"
    url: str | None = None
    """The podman service's socket (podman --remote --url), e.g. a rootless podman's
    under its own user; without one, podman runs locally."""

    def container(self, session_id: str) -> str:
        return f"bright-{session_id}"

    def command_line(self, *args: str) -> list[str]:
        return [self.command, *(["--remote", "--url", self.url] if self.url else []), *args]

    async def ensure(self, session_id: str, spec: SandboxSpec) -> Path:
        """Creates the session's container if it has none, starts it if stopped, and
        returns the directory its proxy socket goes in."""
        name = self.container(session_id)
        if found := await self._inspect(name):
            running, socket_dir = found
            self._make_dir(socket_dir)
            if not running:
                await self._run("start", name)
            return socket_dir
        socket_dir = self._make_dir(self.dir / secrets.token_urlsafe(24))
        bundle = socket_dir / "ca.pem"
        bundle.write_bytes(self.ca.bundle())
        bundle.chmod(0o644)
        await self._run(
            "create",
            "--name", name,
            "--label", f"bright.session={session_id}",
            "--network", "none",
            "--userns", "auto:size=65536",
            "--init",
            "--cap-drop", "all",
            "--security-opt", "no-new-privileges",
            "--mount", f"type=bind,src={socket_dir},dst={SOCKET_DIR}",
            *spec.options,
            spec.image,
            "socat",
            f"TCP-LISTEN:{LISTEN_PORT},bind={LISTEN_HOST},fork,reuseaddr",
            f"UNIX-CONNECT:{SOCKET_DIR}/{SOCKET}",
        )
        await self._run("cp", str(bundle), f"{name}:{CA_PATH}")
        bundle.unlink()
        await self._run("start", name)
        return socket_dir

    def exec(self, session_id: str, spec: SandboxSpec, command: str, args: Sequence[str], env: Mapping[str, str]) -> list[str]:
        """The command that runs `command` in the session's container, on stdio."""
        return self.command_line(
            "exec", "-i", "--user", spec.user, "--workdir", spec.cwd,
            *(f"--env={k}={v}" for k, v in env.items()),
            self.container(session_id), command, *args,
        )

    async def remove(self, session_id: str) -> None:
        name = self.container(session_id)
        found = await self._inspect(name)
        await self._run("rm", "--force", "--time", "5", name, check=False)
        if found:
            shutil.rmtree(found[1], ignore_errors=True)

    async def _inspect(self, name: str) -> tuple[bool, Path] | None:
        template = '{{.State.Running}} {{range .Mounts}}{{if eq .Destination "%s"}}{{.Source}}{{end}}{{end}}'
        code, out = await self._run("container", "inspect", "--format", template % SOCKET_DIR, name, check=False)
        if code != 0:
            return None
        running, _, source = out.strip().partition(" ")
        if not source:
            raise RuntimeError(f"container {name} has no {SOCKET_DIR} mount")
        return running == "true", Path(source)

    def _make_dir(self, path: Path) -> Path:
        """Only the sandbox, which knows its name, can reach into it: the container's
        users are unrelated to the registry's on the host."""
        for d in (self.dir, path):
            d.mkdir(exist_ok=True)
            os.chmod(d, 0o711)
        return path

    async def _run(self, *args: str, check: bool = True) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *self.command_line(*args),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=client_env(),
        )
        out, err = await proc.communicate()
        if check and proc.returncode != 0:
            raise RuntimeError(f"podman {args[0]} failed: {err.decode().strip()}")
        return proc.returncode, out.decode()


@dataclass
class Sandbox:
    """A harness's sandboxes: its spec, run by a podman."""

    spec: SandboxSpec
    podman: Podman

    async def start(
        self,
        session_id: str,
        servers: Sequence[HttpMcpServer | McpServerStdio],
        env: Mapping[str, str],
    ) -> tuple[Egress, list[HttpMcpServer | McpServerStdio]]:
        """Readies the session's container and starts its proxy, with `env` filled
        into its credentials. Returns the proxy, to close when the agent stops, and the
        MCP servers as the agent sees them: through the proxy, with no secrets."""
        socket_dir = await self.podman.ensure(session_id, self.spec)
        policy, visible = self.policy(servers, env)
        egress = Egress(socket_dir / SOCKET, policy, self.podman.ca, session_id)
        await egress.start()
        return egress, visible

    def command(self, session_id: str, command: str, args: Sequence[str], env: Mapping[str, str]) -> list[str]:
        return self.podman.exec(session_id, self.spec, command, args, env)

    async def remove(self, session_id: str) -> None:
        await self.podman.remove(session_id)

    def policy(
        self,
        servers: Sequence[HttpMcpServer | McpServerStdio],
        env: Mapping[str, str],
    ) -> tuple[Policy, list[HttpMcpServer | McpServerStdio]]:
        upstreams = {
            name: Upstream(u.url, fill_headers(u.headers, env), u.paths, u.models)
            for name, u in self.spec.upstreams.items()
        }
        stdio: dict[str, StdioServer] = {}
        visible: list[HttpMcpServer | McpServerStdio] = []
        for s in servers:
            if isinstance(s, HttpMcpServer):
                route = f"mcp-{s.name}"
                path = urlsplit(s.url).path or "/"
                upstreams[route] = Upstream(s.url, {h.name: h.value for h in s.headers}, [path])
                visible.append(s.model_copy(update={"url": f"http://{LISTEN}/{route}", "headers": []}))
            else:
                stdio[s.name] = StdioServer(s.command, s.args, {e.name: e.value for e in s.env})
                visible.append(
                    McpServerStdio(
                        name=s.name,
                        command="socat",
                        args=["STDIO", f"PROXY:{LISTEN_HOST}:{s.name}{STDIO_SUFFIX}:1,proxyport={LISTEN_PORT}"],
                        env=[],
                    )
                )
        policy = Policy(
            allow=self.spec.allow,
            upstreams=upstreams,
            credentials={host: c.fill(env) for host, c in self.spec.credentials.items()},
            stdio=stdio,
        )
        return policy, visible


def agent_env() -> dict[str, str]:
    """What every sandboxed agent gets: the proxy, and the CA it intercepts with."""
    proxy = f"http://{LISTEN}"
    env = {name: proxy for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
    env |= {"NO_PROXY": "", "no_proxy": "", "NODE_USE_ENV_PROXY": "1"}
    for name in ("SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS", "GIT_SSL_CAINFO", "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE"):
        env[name] = CA_PATH
    return env


def client_env() -> dict[str, str]:
    """The podman client's environment: none of the registry's secrets."""
    keep = ("PATH", "HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "TMPDIR", "CONTAINERS_CONF")
    return {k: os.environ[k] for k in keep if k in os.environ}


_VAR = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def fill(template: str, env: Mapping[str, str]) -> str | None:
    """Fills {NAME} from env; None if a variable is unset."""
    if any(name not in env for name in _VAR.findall(template)):
        return None
    return _VAR.sub(lambda m: env[m.group(1)], template)


def fill_headers(headers: Mapping[str, str], env: Mapping[str, str]) -> dict[str, str]:
    filled = {}
    for name, template in headers.items():
        if (value := fill(template, env)) is None:
            log.warning("sandbox header %s left out: a variable it names is unset", name)
        else:
            filled[name] = value
    return filled
