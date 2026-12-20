import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    client_id: str
    client_secret: str
    team_key: str


def _secret(name: str) -> str:
    """A systemd credential named `name`, else the environment variable."""
    if directory := os.environ.get("CREDENTIALS_DIRECTORY"):
        path = Path(directory) / name
        if path.exists():
            return path.read_text().strip()
    return os.environ.get(name, "")


def load_config() -> Config:
    return Config(
        client_id=_secret("LINEAR_CLIENT_ID"),
        client_secret=_secret("LINEAR_CLIENT_SECRET"),
        team_key=os.environ.get("LINEAR_TEAM_KEY") or "JAC",
    )
