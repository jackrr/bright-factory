import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from bright_registry import skills
from bright_registry.skills import Skill
from bright_registry.acp import AcpHarness
from bright_registry.egress import CA, Upstream
from bright_registry.loops import Loop
from bright_registry.sandbox import Credential, McpServer, Podman, Sandbox, SandboxSpec

log = logging.getLogger(__name__)


@dataclass
class TelegramConfig:
    chat_id: str
    bot_token: str | None
    """None when the credential is out of reach, e.g. to the admin CLI."""


@dataclass
class TracingConfig:
    endpoint: str
    project: str = "bright-factory"
    ui_url: str | None = None


@dataclass
class GitHubConfig:
    app_id: int
    private_key: str | None
    """None when the credential is out of reach, e.g. to the admin CLI."""
    webhook_secret: str | None = None
    poll_interval: float = 300


@dataclass
class LinearConfig:
    client_id: str
    client_secret: str
    team_key: str | None = None
    """None: every team of the org, whatever the issues' projects."""
    label: str = "agent-eligible"
    status: str = "Todo"
    poll_interval: float = 300


@dataclass
class RepoToken:
    repos: tuple[str, ...]
    app: GitHubConfig | None = None
    """None: the [github] App."""


@dataclass
class Config:
    db: Path
    harnesses: dict[str, AcpHarness] = field(default_factory=dict)
    default_harness: str | None = None
    telegram: TelegramConfig | None = None
    github: GitHubConfig | None = None
    linear: LinearConfig | None = None
    loops: list[Loop] = field(default_factory=list)
    tracing: TracingConfig | None = None
    web_url: str | None = None
    web_root: Path | None = None
    github_repos: dict[str, RepoToken] = field(default_factory=dict)
    """The repositories, and App, each harness entry's sessions get a GitHub App token for."""
    skills: dict[str, dict[str, Skill]] = field(default_factory=dict)
    """Each harness entry's skills, by name."""


def load(env: dict[str, str] = os.environ) -> Config:
    """Reads the TOML file named by BRIGHT_REGISTRY_CONFIG:

    db = "/var/lib/bright-registry/registry.db"
    sessions_mcp_url = "http://127.0.0.1:8100/mcp"  # default: this registry's own /mcp
    web_url = "https://bright.example"  # the browser client, for push deep links
    web_root = "/path/to/clients/web/dist"  # the built browser client, served at /
    default_harness = "claude-code-sonnet"  # default: the first [harness.*] entry

    # Each harness with models becomes one entry per model, named {harness}-{model}.

    [harness.claude-code]
    command = "claude-agent-acp"
    args = []
    env = { }  # the agent's whole environment, with the sandbox's proxy settings
    models = ["sonnet", "opus"]  # optional
    model_env = "ANTHROPIC_MODEL"  # the variable that names each entry's model; this is the default
    instructions = "..."  # given to this harness's agents after the top-level instructions
    skills = ["/path/to/skills"]  # this harness's agents' skills, after the top-level ones
    github_repos = ["owner/name"]  # its sessions get GH_TOKEN, the [github] App's token for
                                   # these repositories, as loop sessions do for their event's

    [harness.claude-code.github]  # instead of github_repos: the token is this App's
    app_id = 654321
    private_key_file = "/run/secrets/dev-app.pem"  # default:
                                                   # $CREDENTIALS_DIRECTORY/github-{harness}-app-key
    repos = ["owner/name"]

    [harness.claude-code.sandbox]  # required: each session's agent runs in a podman
                                   # container of its own; see sandboxes/README.md
    image = "localhost/bright-agent:latest"
    cwd = "/home/agent"  # the agent's cwd in the sandbox; this is the default
    user = "agent"       # this is the default
    allow = ["github.com", "*.githubusercontent.com", "10.0.0.0/8:5432"]  # reached directly;
                # without a :port, only 443 (or 80 for plain HTTP)
    options = ["--memory=4g"]  # extra `podman create` options

    [harness.claude-code.sandbox.upstream.gateway]  # the agent reaches it at
                                                    # http://127.0.0.1:3128/gateway
    url = "http://127.0.0.1:4000"
    headers = { Authorization = "Bearer {CLAUDE_CODE_OAUTH_TOKEN}" }  # {NAME}: the
                # registry's or the session's variable; unset leaves the header out
    paths = ["/v1/messages"]  # path prefixes the agent may request; default: any
    models = ["claude-*"]  # globs a request body's "model" must match; default: any
    traced = true  # the proxy sets each request's traceparent to the span the agent is
                   # in, as it does for MCP requests; default: false

    [harness.claude-code.sandbox.credentials."api.github.com"]  # HTTPS, intercepted
    headers = { Authorization = "token {GH_TOKEN}" }
    [harness.claude-code.sandbox.credentials."github.com"]
    basic = { username = "x-access-token", password = "{GH_TOKEN}" }

    [sandbox]  # how sandboxes run
    podman = "podman"
    url = "unix:///run/bright-sandbox/podman.sock"  # a podman service; default: local
    dir = "/run/bright-registry/sandbox"  # default: $RUNTIME_DIRECTORY/sandbox
    ca_dir = "/var/lib/bright-registry/sandbox-ca"  # this is the default

    [tracing]
    endpoint = "http://127.0.0.1:6007/v1/traces"  # OTLP/HTTP, e.g. Phoenix
    project = "bright-factory"  # the Phoenix project; this is the default
    ui_url = "http://phoenix.example:6006"  # the Phoenix UI, which clients link session traces to

    # With [tracing], every harness's sandboxes also get a `phoenix` upstream, at
    # http://127.0.0.1:3128/phoenix: the endpoint's origin, since the trace backend
    # serves its UI and API on the port the registry sends spans to, so an agent can
    # fetch the traces its own session makes. A harness that configures an
    # upstream.phoenix of its own keeps it.

    [telegram]  # pushes to a Telegram chat
    chat_id = "123456789"  # the chat to send to
    bot_token_file = "/run/secrets/telegram-bot-token"  # default:
                                                        # $CREDENTIALS_DIRECTORY/telegram-bot-token

    [github]  # a GitHub App, the source of loops with source = "github"
    app_id = 123456
    private_key_file = "/run/secrets/app.pem"  # default: $CREDENTIALS_DIRECTORY/github-app-key
    webhook_secret_file = "/run/secrets/hook"  # default: $CREDENTIALS_DIRECTORY/github-webhook-secret
                                               # without one, webhooks are refused; polling still runs
    poll_interval = 300  # seconds

    [linear]  # a Linear OAuth app, the source of loops with source = "linear"
    client_id_file = "/run/secrets/client-id"  # default: $CREDENTIALS_DIRECTORY/LINEAR_CLIENT_ID,
                                                 # else $LINEAR_CLIENT_ID
    client_secret_file = "/run/secrets/client-secret"  # the same for LINEAR_CLIENT_SECRET
    team_key = "JAC"  # optional: only this team's issues; unset or empty, every team's
                      # issues in the org are eligible, whatever their projects
    label = "agent-eligible"  # the label an eligible issue must have; this is the default
    status = "Todo"  # the status an eligible issue must be in; this is the default
    poll_interval = 300  # seconds

    [loop.code-review]  # seeded loops: made exactly these at every start, and only
                        # changed here; e.g. agents/code-review.toml
    source = "github"
    prompt = "..."
    max_concurrent = 2  # optional: at most this many of the loop's sessions run a turn at once
    triggers = [{ event = "pull_request.opened" }]

    instructions = "..."  # given to every harness's agents at the start of each agent session
    skills = ["/path/to/skills"]  # every harness's agents' skills: directories of <name>/SKILL.md;
                                  # agents are told their names and descriptions after the
                                  # instructions, and load one with the sessions tool load_skill

    [mcp.movies]  # HTTP MCP servers given to every harness's agents, through their
                  # proxy, which sets each request's traceparent to the agent's tool call
    url = "http://localhost/mcp"
    socket = "/run/bright-mcp/movies.sock"  # optional: reached on it, and the URL gives
                                            # only the path

    [mcp.graphiti]
    url = "http://127.0.0.1:8000/mcp"
    headers = { }
    """
    path = env.get("BRIGHT_REGISTRY_CONFIG")
    raw = tomllib.loads(Path(path).read_text()) if path else {}
    state_dir = Path(env.get("STATE_DIRECTORY", "."))
    mcp_url = raw.get("sessions_mcp_url", _sessions_mcp_url(env))
    mcp_servers = [
        McpServer(name, m["url"], m.get("headers", {}), m.get("socket"))
        for name, m in raw.get("mcp", {}).items()
    ]
    harnesses: dict[str, AcpHarness] = {}
    github_repos: dict[str, RepoToken] = {}
    harness_skills: dict[str, dict[str, Skill]] = {}
    podman = None
    for name, h in raw.get("harness", {}).items():
        if "sandbox" not in h:
            raise ValueError(f"harness {name!r} has no sandbox; every agent runs sandboxed")
        repo_token = _repo_token(name, h, "github" in raw, env)
        found = skills.load([*raw.get("skills", []), *h.get("skills", [])])
        if found and not h.get("sessions_mcp_url", mcp_url):
            raise ValueError(f"harness {name!r} has skills but no sessions MCP server to load them")
        instructions = "\n\n".join(
            i for i in (raw.get("instructions"), h.get("instructions"), skills.index(found)) if i
        )
        podman = podman or _podman(raw.get("sandbox", {}), env, state_dir)
        for model in h.get("models") or [None]:
            entry = f"{name}-{model}" if model else name
            if entry in harnesses:
                raise ValueError(f"harness entry {entry!r} is configured twice")
            model_env = {h.get("model_env", "ANTHROPIC_MODEL"): model} if model else {}
            harnesses[entry] = AcpHarness(
                command=h["command"],
                sandbox=Sandbox(_spec(h["sandbox"]), podman),
                args=h.get("args", []),
                env={**h.get("env", {}), **model_env},
                sessions_mcp_url=h.get("sessions_mcp_url", mcp_url),
                mcp_servers=mcp_servers,
                instructions=instructions or None,
            )
            if found:
                harness_skills[entry] = found
            if repo_token:
                github_repos[entry] = repo_token
    default = raw.get("default_harness", next(iter(harnesses), None))
    if default is not None and default not in harnesses:
        raise ValueError(f"default_harness {default!r} is not a configured harness")
    tracing = TracingConfig(**raw["tracing"]) if "tracing" in raw else None
    if tracing is not None:
        _give_sandboxes_the_traces(harnesses, tracing)
    return Config(
        db=Path(raw.get("db", state_dir / "registry.db")),
        harnesses=harnesses,
        default_harness=default,
        telegram=_telegram(raw["telegram"], env) if "telegram" in raw else None,
        github=_github(raw["github"], env) if "github" in raw else None,
        linear=_linear(raw["linear"], env) if "linear" in raw else None,
        loops=[Loop(**{**loop, "name": name}) for name, loop in raw.get("loop", {}).items()],
        tracing=tracing,
        web_url=raw.get("web_url"),
        web_root=Path(raw["web_root"]) if "web_root" in raw else None,
        github_repos=github_repos,
        skills=harness_skills,
    )


def _give_sandboxes_the_traces(harnesses: dict[str, AcpHarness], tracing: TracingConfig) -> None:
    """Every sandbox also gets a route to the traces its session makes: a phoenix
    upstream, at http://LISTEN/phoenix, so an agent can debug them itself. The URL is
    the OTLP endpoint's origin: the trace backend serves its UI and API on the port the
    registry already sends spans to, over the connection the registry trusts. A harness
    that configures an upstream.phoenix of its own keeps it."""
    url = _origin(tracing.endpoint)
    if not url:
        log.warning("tracing endpoint %r has no origin; sandboxes get no phoenix route", tracing.endpoint)
        return
    for harness in harnesses.values():
        harness.sandbox.spec.upstreams.setdefault("phoenix", Upstream(url))


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""


def _sessions_mcp_url(env: dict[str, str]) -> str:
    host = env.get("BRIGHT_REGISTRY_HOST", "127.0.0.1")
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    elif ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = env.get("BRIGHT_REGISTRY_PORT", "8100")
    return f"http://{host}:{port}/mcp"


def _podman(raw: dict, env: dict[str, str], state_dir: Path) -> Podman:
    runtime = env.get("RUNTIME_DIRECTORY")
    default_dir = Path(runtime) / "sandbox" if runtime else state_dir / "sandbox"
    return Podman(
        dir=Path(raw.get("dir", default_dir)),
        ca=CA(Path(raw.get("ca_dir", state_dir / "sandbox-ca"))),
        command=raw.get("podman", "podman"),
        url=raw.get("url"),
    )


def _spec(raw: dict) -> SandboxSpec:
    return SandboxSpec(
        image=raw["image"],
        cwd=raw.get("cwd", "/home/agent"),
        user=raw.get("user", "agent"),
        allow=raw.get("allow", []),
        upstreams={
            name: Upstream(
                u["url"], u.get("headers", {}), u.get("paths", []), u.get("models", []),
                traced=u.get("traced", False),
            )
            for name, u in raw.get("upstream", {}).items()
        },
        credentials={
            host: Credential(
                c.get("headers", {}),
                (c["basic"]["username"], c["basic"]["password"]) if "basic" in c else None,
            )
            for host, c in raw.get("credentials", {}).items()
        },
        options=raw.get("options", []),
    )


def _telegram(raw: dict, env: dict[str, str]) -> TelegramConfig:
    return TelegramConfig(
        chat_id=str(raw["chat_id"]),
        bot_token=_secret(raw.get("bot_token_file"), "telegram-bot-token", env),
    )


def _repo_token(name: str, h: dict, main_app: bool, env: dict[str, str]) -> RepoToken | None:
    if "github" in h:
        if "github_repos" in h:
            raise ValueError(f"harness {name!r} has both github_repos and [github]")
        g = h["github"]
        key = _secret(g.get("private_key_file"), f"github-{name}-app-key", env)
        return RepoToken(_repos(name, g.get("repos")), GitHubConfig(int(g["app_id"]), key))
    if "github_repos" in h:
        if not main_app:
            raise ValueError(f"harness {name!r} has a github_repos but there is no [github]")
        return RepoToken(_repos(name, h["github_repos"]))
    return None


def _repos(name: str, repos: object) -> tuple[str, ...]:
    if (
        not isinstance(repos, list)
        or not repos
        or not all(isinstance(r, str) and r.count("/") == 1 and all(r.split("/")) for r in repos)
    ):
        raise ValueError(f"harness {name!r} github repos must be a non-empty list of owner/name")
    return tuple(repos)


def _github(raw: dict, env: dict[str, str]) -> GitHubConfig:
    return GitHubConfig(
        app_id=int(raw["app_id"]),
        private_key=_secret(raw.get("private_key_file"), "github-app-key", env),
        webhook_secret=_secret(raw.get("webhook_secret_file"), "github-webhook-secret", env),
        poll_interval=raw.get("poll_interval", 300),
    )


def _linear(raw: dict, env: dict[str, str]) -> LinearConfig:
    return LinearConfig(
        client_id=_linear_secret(raw.get("client_id_file"), "LINEAR_CLIENT_ID", env),
        client_secret=_linear_secret(
            raw.get("client_secret_file"), "LINEAR_CLIENT_SECRET", env
        ),
        team_key=raw.get("team_key") or env.get("LINEAR_TEAM_KEY") or None,
        label=raw.get("label", "agent-eligible"),
        status=raw.get("status", "Todo"),
        poll_interval=raw.get("poll_interval", 300),
    )


def _linear_secret(path: str | None, name: str, env: dict[str, str]) -> str:
    if path is not None:
        return Path(path).read_text().strip()
    return _secret(None, name, env) or env.get(name, "")


def _secret(path: str | None, credential: str, env: dict[str, str]) -> str | None:
    """The file's contents; without a path, the systemd credential's, if it exists."""
    if path is None:
        default = Path(env.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / credential
        path = default if default.exists() else None
    return Path(path).read_text().strip() if path else None
