import pytest

from bright_registry import config


def load(tmp_path, toml: str) -> config.Config:
    path = tmp_path / "registry.toml"
    path.write_text(toml)
    return config.load({"BRIGHT_REGISTRY_CONFIG": str(path)})


HARNESSES = """
[harness.claude-code]
command = "claude-agent-acp"

[harness.other]
command = "other-acp"
"""


def test_default_harness_is_the_first_configured(tmp_path):
    assert load(tmp_path, HARNESSES).default_harness == "claude-code"


def test_default_harness_from_config(tmp_path):
    cfg = load(tmp_path, 'default_harness = "other"\n' + HARNESSES)
    assert cfg.default_harness == "other"


def test_default_harness_must_be_configured(tmp_path):
    with pytest.raises(ValueError, match="'nope'"):
        load(tmp_path, 'default_harness = "nope"\n' + HARNESSES)


def test_no_harnesses_no_default(tmp_path):
    assert load(tmp_path, "").default_harness is None


def test_mcp_servers_are_given_to_every_harness(tmp_path):
    path = tmp_path / "registry.toml"
    path.write_text(
        HARNESSES
        + """
[mcp.movies]
command = "movies"
env = { MOVIES_DB_PATH = "/srv/movies.db" }
pass_env = ["TMDB_API_KEY", "UNSET"]
"""
    )
    cfg = config.load({"BRIGHT_REGISTRY_CONFIG": str(path), "TMDB_API_KEY": "k"})

    for harness in cfg.harnesses.values():
        [server] = harness.mcp_servers
        assert server.name == "movies"
        assert server.command == "movies"
        assert {e.name: e.value for e in server.env} == {
            "MOVIES_DB_PATH": "/srv/movies.db",
            "TMDB_API_KEY": "k",
        }


def test_variables_passed_to_mcp_servers_are_withheld_from_agents(tmp_path):
    cfg = load(
        tmp_path,
        """
[harness.claude-code]
command = "claude-agent-acp"

[harness.other]
command = "other-acp"
pass_env = ["TMDB_API_KEY"]

[mcp.movies]
command = "movies"
pass_env = ["TMDB_API_KEY"]
""",
    )

    assert set(cfg.harnesses["claude-code"].withheld_env) == {"TMDB_API_KEY"}
    assert set(cfg.harnesses["other"].withheld_env) == set()


def test_http_mcp_servers_and_instructions_are_given_to_every_harness(tmp_path):
    cfg = load(
        tmp_path,
        'instructions = "Recall first."\n'
        + HARNESSES
        + """
[tracing]
endpoint = "http://phoenix/v1/traces"

[mcp.graphiti]
url = "http://127.0.0.1:8000/mcp"
headers = { Authorization = "Bearer t" }
""",
    )

    for harness in cfg.harnesses.values():
        assert harness.instructions == "Recall first."
        [server] = harness.mcp_servers
        assert server.name == "graphiti"
        assert server.url == "http://127.0.0.1:8000/mcp"
        assert {h.name: h.value for h in server.headers} == {"Authorization": "Bearer t"}


def test_tracing_is_handed_to_mcp_servers(tmp_path):
    cfg = load(
        tmp_path,
        HARNESSES
        + """
[tracing]
endpoint = "http://phoenix/v1/traces"

[mcp.movies]
command = "movies"
""",
    )

    assert cfg.tracing == config.TracingConfig(endpoint="http://phoenix/v1/traces")
    [server] = cfg.harnesses["other"].mcp_servers
    assert {e.name: e.value for e in server.env} == {
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://phoenix/v1/traces",
        "OTEL_SERVICE_NAME": "movies",
        "OTEL_RESOURCE_ATTRIBUTES": "openinference.project.name=bright-factory",
    }


def test_models_expand_a_harness_into_one_entry_per_model(tmp_path):
    cfg = load(
        tmp_path,
        """
[harness.claude-code]
command = "claude-agent-acp"
models = ["sonnet", "opus"]
env = { FOO = "1" }

[harness.opencode]
command = "opencode"
models = ["local"]
model_env = "OPENCODE_MODEL"
""",
    )

    assert list(cfg.harnesses) == ["claude-code-sonnet", "claude-code-opus", "opencode-local"]
    assert cfg.harnesses["claude-code-opus"].env == {"FOO": "1", "ANTHROPIC_MODEL": "opus"}
    assert cfg.harnesses["opencode-local"].env == {"OPENCODE_MODEL": "local"}
    assert cfg.default_harness == "claude-code-sonnet"


def test_entry_names_must_not_collide(tmp_path):
    toml = '[harness.a]\ncommand = "x"\nmodels = ["b"]\n\n[harness.a-b]\ncommand = "y"\n'
    with pytest.raises(ValueError, match="'a-b' is configured twice"):
        load(tmp_path, toml)


def test_github(tmp_path):
    (tmp_path / "github-app-key").write_text("PEM\n")
    path = tmp_path / "registry.toml"
    path.write_text("[github]\napp_id = 7\npoll_interval = 60\n")
    env = {"BRIGHT_REGISTRY_CONFIG": str(path), "CREDENTIALS_DIRECTORY": str(tmp_path)}

    github = config.load(env).github
    assert (github.app_id, github.private_key, github.webhook_secret) == (7, "PEM", None)
    assert github.poll_interval == 60
    assert config.load({"BRIGHT_REGISTRY_CONFIG": str(path)}).github.private_key is None


def test_sandboxed_harness(tmp_path):
    path = tmp_path / "registry.toml"
    path.write_text(
        """
[sandbox]
url = "unix:///run/bright-sandbox/podman.sock"
ca_dir = "%s"

[harness.claude-code]
command = "claude-agent-acp"
models = ["sonnet", "opus"]

[harness.claude-code.sandbox]
image = "localhost/bright-agent:latest"
allow = ["github.com"]

[harness.claude-code.sandbox.upstream.gateway]
url = "http://127.0.0.1:4000"
headers = { Authorization = "Bearer {CLAUDE_CODE_OAUTH_TOKEN}" }

[harness.claude-code.sandbox.credentials."github.com"]
basic = { username = "x-access-token", password = "{GH_TOKEN}" }

[harness.host]
command = "other-acp"
"""
        % (tmp_path / "ca")
    )
    cfg = config.load({"BRIGHT_REGISTRY_CONFIG": str(path), "RUNTIME_DIRECTORY": "/run/bright-registry"})
    sonnet, opus = cfg.harnesses["claude-code-sonnet"].sandbox, cfg.harnesses["claude-code-opus"].sandbox

    assert sonnet.podman is opus.podman
    assert sonnet.podman.url == "unix:///run/bright-sandbox/podman.sock"
    assert str(sonnet.podman.dir) == "/run/bright-registry/sandbox"
    assert sonnet.spec.image == "localhost/bright-agent:latest"
    assert sonnet.spec.allow == ["github.com"]
    assert sonnet.spec.upstreams["gateway"].headers == {"Authorization": "Bearer {CLAUDE_CODE_OAUTH_TOKEN}"}
    assert sonnet.spec.credentials["github.com"].basic == ("x-access-token", "{GH_TOKEN}")
    assert cfg.harnesses["host"].sandbox is None
