import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from movies.letterboxd.importer import ExportPaths, extract_export
from movies.letterboxd.parse import parse_export
from movies.storage.repository import (
    Film,
    count_films,
    find_by_tmdb_id,
    search_films,
    upsert_film,
)
from movies.tmdb.client import TmdbClient
from movies.tmdb.enrich import enrich_film, fetch_metadata, release_year


def import_letterboxd_export(
    conn: sqlite3.Connection,
    export_zip_path: Path,
    tmdb_client: TmdbClient,
    *,
    force: bool = False,
) -> dict:
    if not force and count_films(conn) > 0:
        return {"imported": False, "reason": "library already populated", "film_count": count_films(conn)}

    export_paths: ExportPaths = extract_export(export_zip_path)
    letterboxd_films = parse_export(export_paths)

    now = datetime.now(timezone.utc).isoformat()
    enriched_count = 0
    for lb_film in letterboxd_films.values():
        metadata = enrich_film(tmdb_client, lb_film.title, lb_film.year)

        film = Film(
            letterboxd_uri=lb_film.letterboxd_uri,
            title=lb_film.title,
            year=lb_film.year,
            is_watched=lb_film.is_watched,
            is_watchlist=lb_film.is_watchlist,
            is_liked=lb_film.is_liked,
            user_rating=lb_film.user_rating,
            watched_date=lb_film.watched_date,
            last_refreshed_at=now,
        )
        if metadata is not None:
            film.tmdb_id = metadata.tmdb_id
            film.genres = metadata.genres
            film.director = metadata.director
            film.cast = metadata.cast
            film.country = metadata.country
            film.runtime_minutes = metadata.runtime_minutes
            enriched_count += 1

        upsert_film(conn, film)

    return {
        "imported": True,
        "film_count": len(letterboxd_films),
        "enriched_count": enriched_count,
    }


def search_movies(
    conn: sqlite3.Connection,
    export_zip_path: Path,
    tmdb_client: TmdbClient,
    **filters,
) -> list[Film]:
    if count_films(conn) == 0 and export_zip_path.exists():
        import_letterboxd_export(conn, export_zip_path, tmdb_client)

    return search_films(conn, **filters)


def search_tmdb(
    conn: sqlite3.Connection, tmdb_client: TmdbClient, title: str, year: int | None = None
) -> list[dict]:
    results = []
    for movie in tmdb_client.search_movies(title, year)[:10]:
        film = find_by_tmdb_id(conn, movie["id"])
        results.append(
            {
                "tmdb_id": movie["id"],
                "title": movie.get("title"),
                "year": release_year(movie),
                "overview": movie.get("overview"),
                "is_watched": bool(film and film.is_watched),
                "is_watchlist": bool(film and film.is_watchlist),
            }
        )
    return results


def add_to_watchlist(conn: sqlite3.Connection, tmdb_client: TmdbClient, tmdb_id: int) -> Film:
    film = _library_film(conn, tmdb_client, tmdb_id)
    film.is_watchlist = True
    return upsert_film(conn, film)


def remove_from_watchlist(conn: sqlite3.Connection, tmdb_id: int) -> Film | None:
    film = find_by_tmdb_id(conn, tmdb_id)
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
    film.is_watched = True
    film.is_watchlist = False
    film.watched_date = watched_date or date.today().isoformat()
    if rating is not None:
        film.user_rating = rating
    if liked is not None:
        film.is_liked = liked
    return upsert_film(conn, film)


def _library_film(conn: sqlite3.Connection, tmdb_client: TmdbClient, tmdb_id: int) -> Film:
    if film := find_by_tmdb_id(conn, tmdb_id):
        return film
    metadata = fetch_metadata(tmdb_client, tmdb_id)
    return Film(
        title=metadata.title or f"TMDB {tmdb_id}",
        year=metadata.year,
        tmdb_id=tmdb_id,
        genres=metadata.genres,
        director=metadata.director,
        cast=metadata.cast,
        country=metadata.country,
        runtime_minutes=metadata.runtime_minutes,
    )
