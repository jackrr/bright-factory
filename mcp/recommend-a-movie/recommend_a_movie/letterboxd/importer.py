import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

EXPECTED_FILES = (
    "watched.csv",
    "watchlist.csv",
    "ratings.csv",
    "diary.csv",
    "likes/films.csv",
)


class ExportNotFoundError(FileNotFoundError):
    pass


class ExportMissingFilesError(ValueError):
    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__(f"Letterboxd export zip is missing expected files: {missing}")


@dataclass
class ExportPaths:
    watched: Path
    watchlist: Path
    ratings: Path
    diary: Path
    likes: Path


def extract_export(zip_path: Path, dest_dir: Path | None = None) -> ExportPaths:
    if not zip_path.exists():
        raise ExportNotFoundError(f"Letterboxd export zip not found: {zip_path}")

    extract_to = dest_dir or Path(tempfile.mkdtemp(prefix="recommend-a-movie-export-"))

    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        missing = [f for f in EXPECTED_FILES if f not in names]
        if missing:
            raise ExportMissingFilesError(missing)
        zf.extractall(extract_to)

    return ExportPaths(
        watched=extract_to / "watched.csv",
        watchlist=extract_to / "watchlist.csv",
        ratings=extract_to / "ratings.csv",
        diary=extract_to / "diary.csv",
        likes=extract_to / "likes" / "films.csv",
    )
