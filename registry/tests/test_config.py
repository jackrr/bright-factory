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
