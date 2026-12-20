import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    tmdb_api_key: str
    db_path: Path


def _secret(name: str) -> str:
    """A systemd credential named `name`, else the environment variable."""
    if directory := os.environ.get("CREDENTIALS_DIRECTORY"):
        path = Path(directory) / name
        if path.exists():
            return path.read_text().strip()
    return os.environ.get(name, "")


def load_config() -> Config:
    return Config(
        tmdb_api_key=_secret("TMDB_API_KEY"),
        db_path=Path(os.environ.get("MOVIES_DB_PATH") or Path.home() / ".movies" / "movies.db"),
    )
