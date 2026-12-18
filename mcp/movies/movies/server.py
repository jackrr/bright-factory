import sqlite3

from mcp.server.mcpserver import MCPServer

from movies import tools
from movies.config import Config, load_config
from movies.storage.db import connect
from movies.storage.repository import Film
from movies.tmdb.client import TmdbClient

mcp = MCPServer(
    "movies",
    instructions=(
        "The user's movie library: their watchlist and the films they've watched, "
        "with ratings and TMDB metadata. To recommend something, turn the user's mood, "
        "available time and company into search_movies filters (genre, max_runtime, "
        "is_watchlist=True, ...) and pick from the results. To add, remove or log a "
        "film, find its tmdb_id with search_tmdb first."
    ),
)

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
        "tmdb_id": film.tmdb_id,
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
def import_letterboxd_export(force: bool = False) -> dict:
    """Import the user's Letterboxd data export zip into the library, enriching each
    film with TMDB metadata. Only imports into an empty library, unless force=True;
    a forced import overwrites the imported films' status with the export's."""
    config, conn, tmdb_client = _get_context()
    return tools.import_letterboxd_export(conn, config.import_path, tmdb_client, force=force)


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
    """Search the user's library (watched films and watchlist), filtered by any
    combination of watched/watchlist/liked status, rating, year, director, cast member,
    country, runtime in minutes, and TMDB genre (e.g. Comedy, Horror, Science Fiction)."""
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


@mcp.tool()
def search_tmdb(title: str, year: int | None = None) -> list[dict]:
    """Find films on TMDB by title, with whether each is already watched or on the
    watchlist. Use it to get the tmdb_id for the other tools."""
    _, conn, tmdb_client = _get_context()
    return tools.search_tmdb(conn, tmdb_client, title, year)


@mcp.tool()
def add_to_watchlist(tmdb_id: int) -> dict:
    """Add a film to the user's watchlist by TMDB id."""
    _, conn, tmdb_client = _get_context()
    return _film_to_dict(tools.add_to_watchlist(conn, tmdb_client, tmdb_id))


@mcp.tool()
def remove_from_watchlist(tmdb_id: int) -> dict | None:
    """Remove a film from the user's watchlist by TMDB id. Returns null if the film
    isn't in the library."""
    _, conn, _ = _get_context()
    film = tools.remove_from_watchlist(conn, tmdb_id)
    return _film_to_dict(film) if film else None


@mcp.tool()
def mark_watched(
    tmdb_id: int,
    rating: float | None = None,
    liked: bool | None = None,
    watched_date: str | None = None,
) -> dict:
    """Log a film as watched by TMDB id and take it off the watchlist. rating is
    0.5-5 in half stars; watched_date is YYYY-MM-DD, default today."""
    _, conn, tmdb_client = _get_context()
    film = tools.mark_watched(
        conn, tmdb_client, tmdb_id, rating=rating, liked=liked, watched_date=watched_date
    )
    return _film_to_dict(film)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
