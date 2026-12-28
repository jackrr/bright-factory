from pathlib import Path

import pytest

from bright_registry import config, skills
from bright_registry.sandbox import McpServer


def load(tmp_path, toml: str) -> config.Config:
    path = tmp_path / "registry.toml"
    path.write_text(toml)
    return config.load({"BRIGHT_REGISTRY_CONFIG": str(path), "STATE_DIRECTORY": str(tmp_path)})


HARNESSES = """
[harness.claude-code]
command = "claude-agent-acp"
sandbox = { image = "localhost/bright-agent:latest" }

[harness.other]
command = "other-acp"
sandbox = { image = "localhost/bright-agent:latest" }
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


def test_mcp_servers_and_instructions_are_given_to_every_harness(tmp_path):
    cfg = load(
        tmp_path,
        'instructions = "Recall first."\n'
        + HARNESSES
        + """
[mcp.movies]
url = "http://localhost/mcp"
socket = "/run/bright-mcp/movies.sock"

[mcp.graphiti]
url = "http://127.0.0.1:8000/mcp"
headers = { Authorization = "Bearer t" }
""",
    )

    for harness in cfg.harnesses.values():
        assert harness.instructions == "Recall first."
        assert harness.mcp_servers == [
            McpServer("movies", "http://localhost/mcp", socket="/run/bright-mcp/movies.sock"),
            McpServer("graphiti", "http://127.0.0.1:8000/mcp", {"Authorization": "Bearer t"}),
        ]


def test_harness_instructions_follow_the_top_level_ones(tmp_path):
    cfg = load(
        tmp_path,
        """
instructions = "Recall first."

[harness.dev]
command = "claude-agent-acp"
instructions = "Open a pull request."
sandbox = { image = "i" }

[harness.other]
command = "other-acp"
sandbox = { image = "i" }
""",
    )

    assert cfg.harnesses["dev"].instructions == "Recall first.\n\nOpen a pull request."
    assert cfg.harnesses["other"].instructions == "Recall first."


def skill(root, name, description="Does a thing."):
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nDo it.\n"
    )
    return root


def test_skills_are_listed_after_the_instructions_and_kept_per_entry(tmp_path):
    shared = skill(tmp_path / "shared", "inbox", "The listening inbox.")
    own = skill(tmp_path / "own", "review", "Reviewing a pull request.")
    cfg = load(
        tmp_path,
        f"""
sessions_mcp_url = "http://127.0.0.1:8100/mcp"
instructions = "Recall first."
skills = ["{shared}"]

[harness.dev]
command = "claude-agent-acp"
instructions = "Open a pull request."
skills = ["{own}"]
models = ["sonnet"]
sandbox = {{ image = "i" }}

[harness.other]
command = "other-acp"
sandbox = {{ image = "i" }}
""",
    )

    assert cfg.harnesses["dev-sonnet"].instructions == (
        "Recall first.\n\nOpen a pull request.\n\n# Skills\n\n"
        "Before acting on a request one of these skills covers, call `load_skill` with its name "
        "and follow what it returns.\n\n"
        "- inbox: The listening inbox.\n- review: Reviewing a pull request."
    )
    assert cfg.skills["dev-sonnet"]["review"].body == "# review\n\nDo it."
    assert list(cfg.skills["other"]) == ["inbox"]


def test_skills_need_the_sessions_mcp_server(tmp_path):
    shared = skill(tmp_path / "shared", "inbox")
    with pytest.raises(ValueError, match="no sessions MCP server"):
        load(tmp_path, f'sessions_mcp_url = ""\nskills = ["{shared}"]\n' + HARNESSES)


def test_sessions_mcp_url_defaults_to_the_registry_itself(tmp_path):
    assert load(tmp_path, HARNESSES).harnesses["claude-code"].sessions_mcp_url == (
        "http://127.0.0.1:8100/mcp"
    )

    path = tmp_path / "registry.toml"
    path.write_text(HARNESSES)
    cfg = config.load(
        {
            "BRIGHT_REGISTRY_CONFIG": str(path),
            "STATE_DIRECTORY": str(tmp_path),
            "BRIGHT_REGISTRY_HOST": "0.0.0.0",
            "BRIGHT_REGISTRY_PORT": "9000",
        }
    )
    assert cfg.harnesses["claude-code"].sessions_mcp_url == "http://127.0.0.1:9000/mcp"


def test_a_skill_is_named_after_its_directory(tmp_path):
    root = skill(tmp_path / "s", "inbox")
    (root / "inbox" / "SKILL.md").write_text("---\nname: other\ndescription: d\n---\nbody")
    with pytest.raises(ValueError, match="name must be its directory's"):
        load(tmp_path, f'sessions_mcp_url = "u"\nskills = ["{root}"]\n' + HARNESSES)


def test_the_repos_skills_load():
    root = Path(__file__).parents[2] / "agents" / "assistant" / "skills"
    assert "listening-inbox" in skills.load([root])


def test_github_repos_per_harness_entry(tmp_path):
    cfg = load(
        tmp_path,
        """
[github]
app_id = 1

[harness.dev]
command = "claude-agent-acp"
models = ["opus"]
github_repos = ["o/r", "o/s"]
sandbox = { image = "i" }
""",
    )
    assert cfg.github_repos == {"dev-opus": config.RepoToken(("o/r", "o/s"))}


def test_a_harness_app_of_its_own(tmp_path):
    (tmp_path / "creds").mkdir()
    (tmp_path / "creds" / "github-dev-app-key").write_text("PEM\n")
    path = tmp_path / "registry.toml"
    path.write_text(
        """
[harness.dev]
command = "claude-agent-acp"
sandbox = { image = "i" }
github = { app_id = 7, repos = ["o/r", "o/s"] }
"""
    )
    cfg = config.load(
        {
            "BRIGHT_REGISTRY_CONFIG": str(path),
            "STATE_DIRECTORY": str(tmp_path),
            "CREDENTIALS_DIRECTORY": str(tmp_path / "creds"),
        }
    )
    assert cfg.github is None
    assert cfg.github_repos == {
        "dev": config.RepoToken(("o/r", "o/s"), config.GitHubConfig(7, "PEM"))
    }


def test_github_repos_must_be_a_non_empty_list_of_owner_name(tmp_path):
    for repos in ["[]", '["o/r", "bad"]']:
        with pytest.raises(ValueError, match="non-empty list of owner/name"):
            load(
                tmp_path,
                f'[github]\napp_id = 1\n[harness.dev]\ncommand = "c"\n'
                f"github_repos = {repos}\nsandbox = {{ image = \"i\" }}\n",
            )


def test_a_harness_cannot_have_both_github_repos_and_an_app(tmp_path):
    with pytest.raises(ValueError, match="both"):
        load(
            tmp_path,
            '[github]\napp_id = 1\n[harness.dev]\ncommand = "c"\ngithub_repos = ["o/r"]\n'
            'sandbox = { image = "i" }\ngithub = { app_id = 7, repos = ["o/r"] }\n',
        )


def test_github_repos_need_the_app(tmp_path):
    with pytest.raises(ValueError, match="no \\[github\\]"):
        load(
            tmp_path,
            '[harness.dev]\ncommand = "c"\ngithub_repos = ["o/r"]\nsandbox = { image = "i" }\n',
        )


def test_tracing(tmp_path):
    cfg = load(tmp_path, '[tracing]\nendpoint = "http://phoenix/v1/traces"\n')
    assert cfg.tracing == config.TracingConfig(endpoint="http://phoenix/v1/traces")


def test_tracing_gives_every_sandbox_a_route_to_the_traces(tmp_path):
    # The route is the OTLP endpoint's origin, even with ui_url set: that's the address
    # the registry itself already sends spans to, so it's the one the sandbox can reach.
    cfg = load(
        tmp_path,
        '[tracing]\nendpoint = "http://127.0.0.1:6007/v1/traces"\nui_url = "http://big-guy:6006"\n'
        + HARNESSES,
    )
    for harness in cfg.harnesses.values():
        assert harness.sandbox.spec.upstreams["phoenix"].url == "http://127.0.0.1:6007"


def test_the_route_is_an_origin_even_when_the_endpoint_has_no_port(tmp_path):
    cfg = load(tmp_path, '[tracing]\nendpoint = "https://phoenix.example/v1/traces"\n' + HARNESSES)
    assert cfg.harnesses["claude-code"].sandbox.spec.upstreams["phoenix"].url == (
        "https://phoenix.example"
    )


def test_without_tracing_nothing_reaches_the_traces(tmp_path):
    cfg = load(tmp_path, HARNESSES)
    assert all("phoenix" not in h.sandbox.spec.upstreams for h in cfg.harnesses.values())


def test_a_harness_keeps_its_own_phoenix_upstream(tmp_path):
    cfg = load(
        tmp_path,
        """
[tracing]
endpoint = "http://phoenix/v1/traces"
ui_url = "http://ui"

[harness.dev]
command = "c"

[harness.dev.sandbox]
image = "i"

[harness.dev.sandbox.upstream.phoenix]
url = "http://127.0.0.1:6007"
""",
    )
    assert cfg.harnesses["dev"].sandbox.spec.upstreams["phoenix"].url == "http://127.0.0.1:6007"


def test_models_expand_a_harness_into_one_entry_per_model(tmp_path):
    cfg = load(
        tmp_path,
        """
[harness.claude-code]
command = "claude-agent-acp"
models = ["sonnet", "opus"]
env = { FOO = "1" }
sandbox = { image = "i" }

[harness.opencode]
command = "opencode"
models = ["local"]
model_env = "OPENCODE_MODEL"
sandbox = { image = "i" }
""",
    )

    assert list(cfg.harnesses) == ["claude-code-sonnet", "claude-code-opus", "opencode-local"]
    assert cfg.harnesses["claude-code-opus"].env == {"FOO": "1", "ANTHROPIC_MODEL": "opus"}
    assert cfg.harnesses["opencode-local"].env == {"OPENCODE_MODEL": "local"}
    assert cfg.default_harness == "claude-code-sonnet"


def test_entry_names_must_not_collide(tmp_path):
    toml = (
        '[harness.a]\ncommand = "x"\nmodels = ["b"]\nsandbox = { image = "i" }\n\n'
        '[harness.a-b]\ncommand = "y"\nsandbox = { image = "i" }\n'
    )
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
traced = true

[harness.claude-code.sandbox.credentials."github.com"]
basic = { username = "x-access-token", password = "{GH_TOKEN}" }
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
    assert sonnet.spec.upstreams["gateway"].traced
    assert sonnet.spec.credentials["github.com"].basic == ("x-access-token", "{GH_TOKEN}")


def test_every_harness_is_sandboxed(tmp_path):
    with pytest.raises(ValueError, match="'host' has no sandbox"):
        load(tmp_path, '[harness.host]\ncommand = "other-acp"\n')


def test_linear_source_defaults_and_environment_credentials(tmp_path):
    path = tmp_path / "registry.toml"
    path.write_text("[linear]\n")
    cfg = config.load(
        {
            "BRIGHT_REGISTRY_CONFIG": str(path),
            "STATE_DIRECTORY": str(tmp_path),
            "LINEAR_CLIENT_ID": "client-id",
            "LINEAR_CLIENT_SECRET": "client-secret",
        }
    )

    assert cfg.linear == config.LinearConfig(
        "client-id", "client-secret", None, "agent-eligible", "Todo", 300
    )


def test_linear_source_empty_team_key_polls_the_whole_org(tmp_path):
    path = tmp_path / "registry.toml"
    path.write_text('[linear]\nteam_key = ""\n')
    cfg = config.load(
        {
            "BRIGHT_REGISTRY_CONFIG": str(path),
            "STATE_DIRECTORY": str(tmp_path),
            "LINEAR_CLIENT_ID": "client-id",
            "LINEAR_CLIENT_SECRET": "client-secret",
        }
    )

    assert cfg.linear.team_key is None


def test_linear_source_settings_files_and_credentials(tmp_path):
    (tmp_path / "id").write_text("file-id\n")
    (tmp_path / "secret").write_text("file-secret\n")
    path = tmp_path / "registry.toml"
    path.write_text(
        f"""
[linear]
client_id_file = "{tmp_path / "id"}"
client_secret_file = "{tmp_path / "secret"}"
team_key = "ENG"
label = "dev-agent"
status = "Ready"
poll_interval = 60
"""
    )
    cfg = config.load(
        {
            "BRIGHT_REGISTRY_CONFIG": str(path),
            "STATE_DIRECTORY": str(tmp_path),
            "LINEAR_CLIENT_ID": "env-id",
            "LINEAR_CLIENT_SECRET": "env-secret",
        }
    )

    assert cfg.linear == config.LinearConfig(
        "file-id", "file-secret", "ENG", "dev-agent", "Ready", 60
    )


def test_linear_source_reads_systemd_credentials(tmp_path):
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "LINEAR_CLIENT_ID").write_text("cred-id\n")
    (creds / "LINEAR_CLIENT_SECRET").write_text("cred-secret\n")
    path = tmp_path / "registry.toml"
    path.write_text("[linear]\n")
    cfg = config.load(
        {
            "BRIGHT_REGISTRY_CONFIG": str(path),
            "STATE_DIRECTORY": str(tmp_path),
            "CREDENTIALS_DIRECTORY": str(creds),
            "LINEAR_CLIENT_ID": "env-id",
            "LINEAR_CLIENT_SECRET": "env-secret",
        }
    )

    assert (cfg.linear.client_id, cfg.linear.client_secret) == ("cred-id", "cred-secret")
