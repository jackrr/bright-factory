import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    url: str
    api_key: str
    user: str
    my_libraries: tuple[str, ...]
    friend_libraries: tuple[str, ...]
    link_command: str = ""


def _names(value: str) -> tuple[str, ...]:
    return tuple(name.strip() for name in value.split(",") if name.strip())


def load_config() -> Config:
    return Config(
        url=os.environ.get("JELLYFIN_URL", "").rstrip("/"),
        api_key=os.environ.get("JELLYFIN_API_KEY", ""),
        user=os.environ.get("JELLYFIN_USER", ""),
        my_libraries=_names(os.environ.get("JELLYFIN_MY_LIBRARIES") or "Music"),
        friend_libraries=_names(os.environ.get("JELLYFIN_FRIEND_LIBRARIES", "")),
        link_command=os.environ.get("JELLYFIN_LINK_COMMAND", ""),
    )
