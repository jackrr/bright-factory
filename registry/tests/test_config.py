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


def test_deepagents_harnesses_share_the_gateway_and_checkpoints(tmp_path):
    from bright_assistant import DeepAgentHarness

    path = tmp_path / "registry.toml"
    path.write_text(
        """
default_harness = "assistant-local"

[gateway]
url = "http://gateway.test/v1"

[harness.assistant]
type = "deepagents"
models = ["local", "sonnet"]

[harness.coder]
type = "deepagents"
models = ["local"]
approve = []
cwd = "/srv/work"

[harness.claude-code]
command = "claude-agent-acp"
"""
    )
    cfg = config.load(
        {"BRIGHT_REGISTRY_CONFIG": str(path), "STATE_DIRECTORY": str(tmp_path), "GATEWAY_API_KEY": "k"}
    )

    names = ["assistant-local", "assistant-sonnet", "coder-local", "claude-code"]
    assert list(cfg.harnesses) == names
    assistant, coder = cfg.harnesses["assistant-sonnet"], cfg.harnesses["coder-local"]
    assert isinstance(assistant, DeepAgentHarness)
    assert assistant.model == "sonnet" and assistant.profile.backend == "scratch"
    assert assistant.gateway.api_key == "k"
    assert assistant.checkpoints is coder.checkpoints
    assert assistant.checkpoints.path == tmp_path / "checkpoints.db"
    assert coder.profile.backend == "shell" and coder.profile.approve == ()
    assert coder.cwd == "/srv/work"
    assert list(assistant.harnesses) == names


def test_deepagents_harnesses_need_models(tmp_path):
    with pytest.raises(ValueError, match="needs models"):
        load(tmp_path, '[harness.assistant]\ntype = "deepagents"\n')
