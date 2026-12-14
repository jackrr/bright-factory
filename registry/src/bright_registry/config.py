import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from bright_registry.acp import AcpHarness


@dataclass
class Config:
    db: Path
    harnesses: dict[str, AcpHarness] = field(default_factory=dict)


def load(env: dict[str, str] = os.environ) -> Config:
    """Reads the TOML file named by BRIGHT_REGISTRY_CONFIG:

    db = "/var/lib/bright-registry/registry.db"
    sessions_mcp_url = "http://127.0.0.1:8100/mcp"

    [harness.claude-code]
    command = "claude-code-acp"
    args = []
    cwd = "/srv/work"
    env = { }
    """
    path = env.get("BRIGHT_REGISTRY_CONFIG")
    raw = tomllib.loads(Path(path).read_text()) if path else {}
    state_dir = Path(env.get("STATE_DIRECTORY", "."))
    mcp_url = raw.get("sessions_mcp_url")
    return Config(
        db=Path(raw.get("db", state_dir / "registry.db")),
        harnesses={
            name: AcpHarness(
                command=h["command"],
                args=h.get("args", []),
                cwd=h.get("cwd", os.getcwd()),
                env=h.get("env", {}),
                sessions_mcp_url=h.get("sessions_mcp_url", mcp_url),
            )
            for name, h in raw.get("harness", {}).items()
        },
    )
