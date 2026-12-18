import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    tmdb_api_key: str
    db_path: Path


def load_config() -> Config:
    return Config(
        tmdb_api_key=os.environ.get("TMDB_API_KEY", ""),
        db_path=Path(os.environ.get("MOVIES_DB_PATH") or Path.home() / ".movies" / "movies.db"),
    )
