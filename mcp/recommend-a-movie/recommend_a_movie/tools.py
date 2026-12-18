import sqlite3
from datetime import datetime, timezone

from recommend_a_movie.letterboxd.importer import ExportPaths, extract_export
from recommend_a_movie.letterboxd.parse import parse_export
from recommend_a_movie.storage.repository import Film, count_films, search_films, upsert_film
from recommend_a_movie.tmdb.client import TmdbClient
from recommend_a_movie.tmdb.enrich import enrich_film


def refresh_user_data(
    conn: sqlite3.Connection,
    export_zip_path,
    tmdb_client: TmdbClient,
    *,
    force: bool = False,
) -> dict:
    if not force and count_films(conn) > 0:
        return {"refreshed": False, "reason": "cache already populated", "film_count": count_films(conn)}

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
        "refreshed": True,
        "film_count": len(letterboxd_films),
        "enriched_count": enriched_count,
    }


def search_movies(
    conn: sqlite3.Connection,
    export_zip_path,
    tmdb_client: TmdbClient,
    **filters,
) -> list[Film]:
    if count_films(conn) == 0:
        refresh_user_data(conn, export_zip_path, tmdb_client)

    return search_films(conn, **filters)
