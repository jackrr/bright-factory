import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from functools import cache
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from movies import tools, tracing
from movies.config import load_config
from movies.serve import serve
from movies.storage.db import connect
from movies.storage.repository import Film, search_films
from movies.tmdb.client import TmdbClient

mcp = MCPServer(
    "movies",
    instructions=(
        "The user's movie library: their watchlist and the films they've watched, "
        "with ratings, likes and TMDB metadata. To recommend something, first learn their "
        "taste from the films they liked or rated highly (search_movies with is_liked=True, "
        "or min_rating=4): the directors, cast, genres, countries and eras those share. "
        "Then turn the user's mood, available time and company into search_movies filters "
        "(genre, max_runtime, is_watchlist=True, ...) and pick from the results what fits "
        "that taste best. When the user says whether they liked a film they watched, "
        "record it with mark_watched's liked. To add, remove or log a "
        "film, find its tmdb_id with search_tmdb first; when several films match, "
        "get_tmdb_details tells them apart."
    ),
)


@cache
def _tmdb() -> TmdbClient:
    return TmdbClient(api_key=load_config().tmdb_api_key)


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    """A connection per tool call: calls run on worker threads, at the same time."""
    with closing(connect(load_config().db_path)) as conn:
        yield conn


def _film_to_dict(film: Film) -> dict:
    return {
        "title": film.title,
        "year": film.year,
        "tmdb_id": film.tmdb_id,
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
    with _db() as conn:
        films = search_films(
            conn,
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
    """Find films on TMDB by title, with whether each is already watched, liked or on
    the watchlist. Use it to get the tmdb_id for the other tools. TMDB matches titles
    closely, so when no result's title matches the one asked for, search again with
    other plausible spellings: the user may have mistyped it, or spelled it right
    and the title itself is unusual (e.g. "Werwulf", not "Werewolf")."""
    with _db() as conn:
        return tools.search_tmdb(conn, _tmdb(), title, year)


@mcp.tool()
def get_tmdb_details(tmdb_ids: Annotated[list[int], Field(min_length=1, max_length=10)]) -> list[dict]:
    """Director, cast, genres, runtime, country and overview of films by TMDB id, with
    whether each is already watched, liked or on the watchlist. Use it to tell apart films
    that share a title, or when the user asks about a film."""
    with _db() as conn:
        return tools.tmdb_details(conn, _tmdb(), tmdb_ids)


@mcp.tool()
def add_to_watchlist(tmdb_id: int) -> dict:
    """Add a film to the user's watchlist by TMDB id."""
    with _db() as conn:
        return _film_to_dict(tools.add_to_watchlist(conn, _tmdb(), tmdb_id))


@mcp.tool()
def remove_from_watchlist(tmdb_id: int) -> dict | None:
    """Remove a film from the user's watchlist by TMDB id. Returns null if the film
    isn't in the library."""
    with _db() as conn:
        film = tools.remove_from_watchlist(conn, tmdb_id)
    return _film_to_dict(film) if film else None


@mcp.tool()
def mark_watched(
    tmdb_id: int,
    rating: float | None = None,
    liked: bool | None = None,
    watched_date: str | None = None,
) -> dict:
    """Log a film as watched by TMDB id and take it off the watchlist, or change the
    rating or like of a film already watched. rating is 0.5-5 in half stars;
    watched_date is YYYY-MM-DD, default the date already logged, else today."""
    with _db() as conn:
        film = tools.mark_watched(
            conn, _tmdb(), tmdb_id, rating=rating, liked=liked, watched_date=watched_date
        )
    return _film_to_dict(film)


def main() -> None:
    tracing.setup(mcp)
    serve(mcp)


if __name__ == "__main__":
    main()
