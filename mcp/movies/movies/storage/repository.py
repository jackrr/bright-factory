import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class Film:
    title: str
    letterboxd_uri: str | None = None
    id: int | None = None
    year: int | None = None
    is_watched: bool = False
    is_watchlist: bool = False
    is_liked: bool = False
    user_rating: float | None = None
    watched_date: str | None = None
    tmdb_id: int | None = None
    genres: list[str] = field(default_factory=list)
    director: str | None = None
    cast: list[str] = field(default_factory=list)
    country: str | None = None
    runtime_minutes: int | None = None
    last_refreshed_at: str | None = None


_COLUMNS = (
    "letterboxd_uri", "title", "year", "is_watched", "is_watchlist", "is_liked",
    "user_rating", "watched_date", "tmdb_id", "genres", "director", "cast",
    "country", "runtime_minutes", "last_refreshed_at",
)
_QUOTED = [f'"{c}"' for c in _COLUMNS]


def upsert_film(conn: sqlite3.Connection, film: Film) -> Film:
    """Updates the film by id, else by letterboxd_uri, else inserts it. Sets film.id."""
    values = (
        film.letterboxd_uri,
        film.title,
        film.year,
        int(film.is_watched),
        int(film.is_watchlist),
        int(film.is_liked),
        film.user_rating,
        film.watched_date,
        film.tmdb_id,
        json.dumps(film.genres),
        film.director,
        json.dumps(film.cast),
        film.country,
        film.runtime_minutes,
        film.last_refreshed_at or datetime.now(timezone.utc).isoformat(),
    )
    if film.id is not None:
        assignments = ", ".join(f"{c} = ?" for c in _QUOTED)
        conn.execute(f"UPDATE films SET {assignments} WHERE id = ?", (*values, film.id))
    else:
        updates = ", ".join(f"{c} = excluded.{c}" for c in _QUOTED[1:])
        (film.id,) = conn.execute(
            f"""
            INSERT INTO films ({", ".join(_QUOTED)}) VALUES ({", ".join("?" * len(_QUOTED))})
            ON CONFLICT(letterboxd_uri) DO UPDATE SET {updates}
            RETURNING id
            """,
            values,
        ).fetchone()
    conn.commit()
    return film


def find_by_tmdb_id(conn: sqlite3.Connection, tmdb_id: int) -> Film | None:
    row = conn.execute(
        "SELECT * FROM films WHERE tmdb_id = ? ORDER BY id LIMIT 1", (tmdb_id,)
    ).fetchone()
    return _row_to_film(row) if row else None


def count_films(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM films").fetchone()[0]


def _row_to_film(row: sqlite3.Row) -> Film:
    return Film(
        id=row["id"],
        letterboxd_uri=row["letterboxd_uri"],
        title=row["title"],
        year=row["year"],
        is_watched=bool(row["is_watched"]),
        is_watchlist=bool(row["is_watchlist"]),
        is_liked=bool(row["is_liked"]),
        user_rating=row["user_rating"],
        watched_date=row["watched_date"],
        tmdb_id=row["tmdb_id"],
        genres=json.loads(row["genres"]) if row["genres"] else [],
        director=row["director"],
        cast=json.loads(row["cast"]) if row["cast"] else [],
        country=row["country"],
        runtime_minutes=row["runtime_minutes"],
        last_refreshed_at=row["last_refreshed_at"],
    )


def search_films(
    conn: sqlite3.Connection,
    *,
    is_watched: bool | None = None,
    is_watchlist: bool | None = None,
    is_liked: bool | None = None,
    min_rating: float | None = None,
    max_rating: float | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    director: str | None = None,
    cast_member: str | None = None,
    country: str | None = None,
    min_runtime: int | None = None,
    max_runtime: int | None = None,
    genre: str | None = None,
) -> list[Film]:
    clauses: list[str] = []
    params: list[Any] = []

    if is_watched is not None:
        clauses.append("is_watched = ?")
        params.append(int(is_watched))
    if is_watchlist is not None:
        clauses.append("is_watchlist = ?")
        params.append(int(is_watchlist))
    if is_liked is not None:
        clauses.append("is_liked = ?")
        params.append(int(is_liked))
    if min_rating is not None:
        clauses.append("user_rating >= ?")
        params.append(min_rating)
    if max_rating is not None:
        clauses.append("user_rating <= ?")
        params.append(max_rating)
    if min_year is not None:
        clauses.append("year >= ?")
        params.append(min_year)
    if max_year is not None:
        clauses.append("year <= ?")
        params.append(max_year)
    if director is not None:
        clauses.append("director LIKE ?")
        params.append(f"%{director}%")
    if cast_member is not None:
        clauses.append('"cast" LIKE ?')
        params.append(f"%{cast_member}%")
    if country is not None:
        clauses.append("country LIKE ?")
        params.append(f"%{country}%")
    if min_runtime is not None:
        clauses.append("runtime_minutes >= ?")
        params.append(min_runtime)
    if max_runtime is not None:
        clauses.append("runtime_minutes <= ?")
        params.append(max_runtime)
    if genre is not None:
        clauses.append("genres LIKE ?")
        params.append(f"%{genre}%")

    query = "SELECT * FROM films"
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY title"

    rows = conn.execute(query, params).fetchall()
    return [_row_to_film(row) for row in rows]
