import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    tmdb_api_key: str
    db_path: Path
    import_path: Path


def load_config() -> Config:
    tmdb_api_key = os.environ.get("TMDB_API_KEY", "")

    db_path = Path(
        os.environ.get("RECOMMEND_A_MOVIE_DB_PATH")
        or Path.home() / ".recommend-a-movie" / "cache.db"
    )

    import_path_env = os.environ.get("LETTERBOXD_EXPORT_PATH")
    import_path = Path(import_path_env) if import_path_env else _default_export_zip()

    return Config(tmdb_api_key=tmdb_api_key, db_path=db_path, import_path=import_path)


def _default_export_zip() -> Path:
    repo_root = Path(__file__).resolve().parent.parent
    matches = sorted(repo_root.glob("letterboxd-*.zip"))
    if matches:
        return matches[-1]
    return repo_root / "letterboxd-export.zip"
