import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    url: str
    api_key: str
    user: str
    my_libraries: tuple[str, ...]
    friend_libraries: tuple[str, ...]
    link_command: str = ""
    token: str = ""


def _names(value: str) -> tuple[str, ...]:
    return tuple(name.strip() for name in value.split(",") if name.strip())


def _secret(name: str) -> str:
    """A systemd credential named `name`, else the environment variable."""
    if directory := os.environ.get("CREDENTIALS_DIRECTORY"):
        path = Path(directory) / name
        if path.exists():
            return path.read_text().strip()
    return os.environ.get(name, "")


def load_config() -> Config:
    return Config(
        url=os.environ.get("JELLYFIN_URL", "").rstrip("/"),
        api_key=_secret("JELLYFIN_API_KEY"),
        user=os.environ.get("JELLYFIN_USER", ""),
        my_libraries=_names(os.environ.get("JELLYFIN_MY_LIBRARIES") or "Music"),
        friend_libraries=_names(os.environ.get("JELLYFIN_FRIEND_LIBRARIES", "")),
        link_command=os.environ.get("JELLYFIN_LINK_COMMAND", ""),
        token=_secret("MCP_TOKEN"),
    )
