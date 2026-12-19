import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    client_id: str
    client_secret: str
    team_key: str


def load_config() -> Config:
    return Config(
        client_id=os.environ.get("LINEAR_CLIENT_ID", ""),
        client_secret=os.environ.get("LINEAR_CLIENT_SECRET", ""),
        team_key=os.environ.get("LINEAR_TEAM_KEY") or "JAC",
    )
