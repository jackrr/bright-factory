import sqlite3

from mcp.server.mcpserver import MCPServer

from recommend_a_movie.config import Config, load_config
from recommend_a_movie.storage.db import connect
from recommend_a_movie.storage.repository import Film
from recommend_a_movie.tmdb.client import TmdbClient
from recommend_a_movie import tools

mcp = MCPServer("recommend-a-movie")

_config: Config | None = None
_conn: sqlite3.Connection | None = None
_tmdb_client: TmdbClient | None = None


def _get_context() -> tuple[Config, sqlite3.Connection, TmdbClient]:
    global _config, _conn, _tmdb_client
    if _config is None:
        _config = load_config()
    if _conn is None:
        _conn = connect(_config.db_path)
    if _tmdb_client is None:
        _tmdb_client = TmdbClient(api_key=_config.tmdb_api_key)
    return _config, _conn, _tmdb_client


def _film_to_dict(film: Film) -> dict:
    return {
        "title": film.title,
        "year": film.year,
        "letterboxd_uri": film.letterboxd_uri,
        "is_watched": film.is_watched,
        "is_watchlist": film.is_watchlist,
        "is_liked": film.is_liked,
        "user_rating": film.user_rating,
        "watched_date": film.watched_date,
        "genres": film.genres,
        "director": film.director,
        "cast": film.cast,
        "country": film.country,
        "runtime_minutes": film.runtime_minutes,
    }


@mcp.tool()
def refresh_user_data(force: bool = False) -> dict:
    """Refresh the local movie cache from the Letterboxd export zip, enriching each
    film with TMDB metadata. Only re-imports if the cache is empty, unless force=True."""
    config, conn, tmdb_client = _get_context()
    return tools.refresh_user_data(conn, config.import_path, tmdb_client, force=force)


@mcp.tool()
def search_movies(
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
) -> list[dict]:
    """Search the user's Letterboxd films (watched and/or watchlist), filtered by any
    combination of watched/watchlist/liked status, rating, year, director, cast member,
    country, runtime, and genre. Refreshes the cache first if it's empty."""
    config, conn, tmdb_client = _get_context()
    films = tools.search_movies(
        conn,
        config.import_path,
        tmdb_client,
        is_watched=is_watched,
        is_watchlist=is_watchlist,
        is_liked=is_liked,
        min_rating=min_rating,
        max_rating=max_rating,
        min_year=min_year,
        max_year=max_year,
        director=director,
        cast_member=cast_member,
        country=country,
        min_runtime=min_runtime,
        max_runtime=max_runtime,
        genre=genre,
    )
    return [_film_to_dict(f) for f in films]


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
