import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from acp.schema import EnvVariable, HttpHeader, HttpMcpServer, McpServerStdio

from bright_registry.acp import AcpHarness
from bright_registry.loops import Loop


@dataclass
class NtfyConfig:
    url: str
    token: str | None = None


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
class Config:
    db: Path
    harnesses: dict[str, AcpHarness] = field(default_factory=dict)
    default_harness: str | None = None
    ntfy: NtfyConfig | None = None
    github: GitHubConfig | None = None
    loops: list[Loop] = field(default_factory=list)
    tracing: TracingConfig | None = None
    web_url: str | None = None
    web_root: Path | None = None


def load(env: dict[str, str] = os.environ) -> Config:
    """Reads the TOML file named by BRIGHT_REGISTRY_CONFIG:

    db = "/var/lib/bright-registry/registry.db"
    sessions_mcp_url = "http://127.0.0.1:8100/mcp"
    web_url = "https://bright.example"  # the browser client, for push deep links
    web_root = "/path/to/clients/web/dist"  # the built browser client, served at /
    default_harness = "claude-code-sonnet"  # default: the first [harness.*] entry

    # Each harness with models becomes one entry per model, named {harness}-{model}.

    [harness.claude-code]
    command = "claude-agent-acp"
    args = []
    cwd = "/srv/work"
    env = { }
    pass_env = []  # agents get the registry's environment, less what [mcp.*] pass_env
                   # names; list a variable here to give it to this harness's agents too
    models = ["sonnet", "opus"]  # optional
    model_env = "ANTHROPIC_MODEL"  # the variable that names each entry's model; this is the default

    [tracing]
    endpoint = "http://127.0.0.1:6007/v1/traces"  # OTLP/HTTP, e.g. Phoenix
    project = "bright-factory"  # the Phoenix project; this is the default
    ui_url = "http://phoenix.example:6006"  # the Phoenix UI, which clients link session traces to

    [ntfy]
    url = "https://ntfy.example/bright"  # the topic
    token_file = "/run/secrets/ntfy-token"  # default: $CREDENTIALS_DIRECTORY/ntfy-token

    [github]  # a GitHub App, the source of loops with source = "github"
    app_id = 123456
    private_key_file = "/run/secrets/app.pem"  # default: $CREDENTIALS_DIRECTORY/github-app-key
    webhook_secret_file = "/run/secrets/hook"  # default: $CREDENTIALS_DIRECTORY/github-webhook-secret
                                               # without one, webhooks are refused; polling still runs
    poll_interval = 300  # seconds

    [loop.code-review]  # seeded loops: made exactly these at every start, and only
                        # changed here; e.g. agents/code-review.toml
    source = "github"
    prompt = "..."
    triggers = [{ event = "pull_request.opened" }]

    instructions = "..."  # given to every harness's agents at the start of each agent session

    [mcp.movies]  # stdio MCP servers given to every harness's agents; with [tracing],
                  # they get OTEL_* exporter variables and the session's TRACEPARENT
    command = "movies"
    args = []
    env = { }
    pass_env = ["TMDB_API_KEY"]  # copied from the registry's environment, and kept
                                 # from the agents' own

    [mcp.graphiti]  # an HTTP MCP server, given to every harness's agents too
    url = "http://127.0.0.1:8000/mcp"
    headers = { }
    """
    path = env.get("BRIGHT_REGISTRY_CONFIG")
    raw = tomllib.loads(Path(path).read_text()) if path else {}
    state_dir = Path(env.get("STATE_DIRECTORY", "."))
    mcp_url = raw.get("sessions_mcp_url")
    tracing = TracingConfig(**raw["tracing"]) if "tracing" in raw else None
    mcp_servers = [
        _mcp_server(name, m, env, tracing) for name, m in raw.get("mcp", {}).items()
    ]
    mcp_secrets = {k for m in raw.get("mcp", {}).values() for k in m.get("pass_env", [])}
    harnesses: dict[str, AcpHarness] = {}
    for name, h in raw.get("harness", {}).items():
        for model in h.get("models") or [None]:
            entry = f"{name}-{model}" if model else name
            if entry in harnesses:
                raise ValueError(f"harness entry {entry!r} is configured twice")
            model_env = {h.get("model_env", "ANTHROPIC_MODEL"): model} if model else {}
            harnesses[entry] = AcpHarness(
                command=h["command"],
                args=h.get("args", []),
                cwd=h.get("cwd", os.getcwd()),
                env={**h.get("env", {}), **model_env},
                sessions_mcp_url=h.get("sessions_mcp_url", mcp_url),
                mcp_servers=mcp_servers,
                instructions=raw.get("instructions"),
                withheld_env=mcp_secrets - set(h.get("pass_env", [])),
            )
    default = raw.get("default_harness", next(iter(harnesses), None))
    if default is not None and default not in harnesses:
        raise ValueError(f"default_harness {default!r} is not a configured harness")
    return Config(
        db=Path(raw.get("db", state_dir / "registry.db")),
        harnesses=harnesses,
        default_harness=default,
        ntfy=_ntfy(raw["ntfy"], env) if "ntfy" in raw else None,
        github=_github(raw["github"], env) if "github" in raw else None,
        loops=[Loop(**{**loop, "name": name}) for name, loop in raw.get("loop", {}).items()],
        tracing=tracing,
        web_url=raw.get("web_url"),
        web_root=Path(raw["web_root"]) if "web_root" in raw else None,
    )


def _mcp_server(
    name: str, raw: dict, env: dict[str, str], tracing: TracingConfig | None
) -> HttpMcpServer | McpServerStdio:
    if "url" in raw:
        return HttpMcpServer(
            type="http",
            name=name,
            url=raw["url"],
            headers=[HttpHeader(name=k, value=v) for k, v in raw.get("headers", {}).items()],
        )
    variables = {**raw.get("env", {}), **{k: env[k] for k in raw.get("pass_env", []) if k in env}}
    if tracing:
        variables |= {
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": tracing.endpoint,
            "OTEL_SERVICE_NAME": name,
            "OTEL_RESOURCE_ATTRIBUTES": f"openinference.project.name={tracing.project}",
        }
    return McpServerStdio(
        name=name,
        command=raw["command"],
        args=raw.get("args", []),
        env=[EnvVariable(name=k, value=v) for k, v in variables.items()],
    )


def _ntfy(raw: dict, env: dict[str, str]) -> NtfyConfig:
    return NtfyConfig(url=raw["url"], token=_secret(raw.get("token_file"), "ntfy-token", env))


def _github(raw: dict, env: dict[str, str]) -> GitHubConfig:
    return GitHubConfig(
        app_id=int(raw["app_id"]),
        private_key=_secret(raw.get("private_key_file"), "github-app-key", env),
        webhook_secret=_secret(raw.get("webhook_secret_file"), "github-webhook-secret", env),
        poll_interval=raw.get("poll_interval", 300),
    )


def _secret(path: str | None, credential: str, env: dict[str, str]) -> str | None:
    """The file's contents; without a path, the systemd credential's, if it exists."""
    if path is None:
        default = Path(env.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / credential
        path = default if default.exists() else None
    return Path(path).read_text().strip() if path else None
