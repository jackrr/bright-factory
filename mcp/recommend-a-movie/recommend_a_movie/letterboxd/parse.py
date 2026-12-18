import csv
from dataclasses import dataclass, field
from pathlib import Path

from recommend_a_movie.letterboxd.importer import ExportPaths


@dataclass
class LetterboxdFilm:
    letterboxd_uri: str
    title: str
    year: int | None
    is_watched: bool = False
    is_watchlist: bool = False
    is_liked: bool = False
    user_rating: float | None = None
    watched_date: str | None = None
    tags: list[str] = field(default_factory=list)


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _parse_year(raw: str) -> int | None:
    return int(raw) if raw else None


def _parse_rating(raw: str | None) -> float | None:
    return float(raw) if raw else None


def parse_export(paths: ExportPaths) -> dict[str, LetterboxdFilm]:
    films: dict[str, LetterboxdFilm] = {}

    def get_or_create(uri: str, title: str, year_raw: str) -> LetterboxdFilm:
        if uri not in films:
            films[uri] = LetterboxdFilm(
                letterboxd_uri=uri, title=title, year=_parse_year(year_raw)
            )
        return films[uri]

    for row in _read_csv_rows(paths.watched):
        film = get_or_create(row["Letterboxd URI"], row["Name"], row["Year"])
        film.is_watched = True

    for row in _read_csv_rows(paths.watchlist):
        film = get_or_create(row["Letterboxd URI"], row["Name"], row["Year"])
        film.is_watchlist = True

    for row in _read_csv_rows(paths.likes):
        film = get_or_create(row["Letterboxd URI"], row["Name"], row["Year"])
        film.is_liked = True

    for row in _read_csv_rows(paths.ratings):
        film = get_or_create(row["Letterboxd URI"], row["Name"], row["Year"])
        rating = _parse_rating(row.get("Rating"))
        if rating is not None:
            film.user_rating = rating

    for row in _read_csv_rows(paths.diary):
        film = get_or_create(row["Letterboxd URI"], row["Name"], row["Year"])
        film.is_watched = True
        rating = _parse_rating(row.get("Rating"))
        if rating is not None:
            film.user_rating = rating
        watched_date = row.get("Watched Date")
        if watched_date:
            film.watched_date = watched_date
        tags = row.get("Tags")
        if tags:
            film.tags = [t.strip() for t in tags.split(",") if t.strip()]

    return films
