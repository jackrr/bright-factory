import sqlite3
from dataclasses import asdict
from datetime import date

from movies.storage.repository import Film, find_film, upsert_film
from movies.tmdb.client import TmdbClient
from movies.tmdb.enrich import fetch_metadata, release_year


def search_tmdb(
    conn: sqlite3.Connection, tmdb_client: TmdbClient, title: str, year: int | None = None
) -> list[dict]:
    results = []
    for movie in tmdb_client.search_movies(title, year)[:10]:
        film = find_film(conn, movie["id"])
        results.append(
            {
                "tmdb_id": movie["id"],
                "title": movie.get("title"),
                "year": release_year(movie),
                "overview": movie.get("overview"),
                "is_watched": bool(film and film.is_watched),
                "is_watchlist": bool(film and film.is_watchlist),
                "is_liked": bool(film and film.is_liked),
            }
        )
    return results


def tmdb_details(
    conn: sqlite3.Connection, tmdb_client: TmdbClient, tmdb_ids: list[int]
) -> list[dict]:
    results = []
    for tmdb_id in tmdb_ids:
        metadata = fetch_metadata(tmdb_client, tmdb_id)
        film = find_film(conn, tmdb_id)
        results.append(
            {
                **asdict(metadata),
                "is_watched": bool(film and film.is_watched),
                "is_watchlist": bool(film and film.is_watchlist),
                "is_liked": bool(film and film.is_liked),
            }
        )
    return results


def add_to_watchlist(conn: sqlite3.Connection, tmdb_client: TmdbClient, tmdb_id: int) -> Film:
    film = _library_film(conn, tmdb_client, tmdb_id)
    film.is_watchlist = True
    return upsert_film(conn, film)


def remove_from_watchlist(conn: sqlite3.Connection, tmdb_id: int) -> Film | None:
    film = find_film(conn, tmdb_id)
    if film is None:
        return None
    film.is_watchlist = False
    return upsert_film(conn, film)


def mark_watched(
    conn: sqlite3.Connection,
    tmdb_client: TmdbClient,
    tmdb_id: int,
    *,
    rating: float | None = None,
    liked: bool | None = None,
    watched_date: str | None = None,
) -> Film:
    film = _library_film(conn, tmdb_client, tmdb_id)
    film.watched_date = watched_date or film.watched_date or date.today().isoformat()
    film.is_watched = True
    film.is_watchlist = False
    if rating is not None:
        film.user_rating = rating
    if liked is not None:
        film.is_liked = liked
    return upsert_film(conn, film)


def _library_film(conn: sqlite3.Connection, tmdb_client: TmdbClient, tmdb_id: int) -> Film:
    if film := find_film(conn, tmdb_id):
        return film
    metadata = fetch_metadata(tmdb_client, tmdb_id)
    return Film(
        tmdb_id=tmdb_id,
        title=metadata.title or f"TMDB {tmdb_id}",
        year=metadata.year,
        genres=metadata.genres,
        director=metadata.director,
        cast=metadata.cast,
        country=metadata.country,
        runtime_minutes=metadata.runtime_minutes,
    )
