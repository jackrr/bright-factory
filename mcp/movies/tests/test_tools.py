import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from movies.storage.db import connect
from movies.storage.repository import Film, count_films, find_film, upsert_film
from movies.tmdb.client import TmdbClient, TmdbError
from movies.tools import (
    add_to_watchlist,
    mark_watched,
    remove_from_watchlist,
    search_tmdb,
    tmdb_details,
)

FIXTURES = Path(__file__).parent / "fixtures"
PARASITE = 496243


@pytest.fixture
def conn():
    connection = connect(":memory:")
    yield connection
    connection.close()


def tmdb_client() -> TmdbClient:
    responses = {
        "/3/search/movie": "tmdb_search_parasite.json",
        f"/3/movie/{PARASITE}": "tmdb_details_parasite.json",
        f"/3/movie/{PARASITE}/credits": "tmdb_credits_parasite.json",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        name = responses.get(request.url.path)
        if name is None:
            raise AssertionError(f"unexpected request: {request.url}")
        return httpx.Response(200, json=json.loads((FIXTURES / name).read_text()))

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="https://api.themoviedb.org/3", transport=transport)
    return TmdbClient(api_key="test-key", http_client=http_client)


def offline_client() -> TmdbClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request: {request.url}")

    transport = httpx.MockTransport(handler)
    return TmdbClient(api_key="test-key", http_client=httpx.Client(transport=transport))


def test_search_tmdb_marks_library_status(conn):
    client = tmdb_client()
    add_to_watchlist(conn, client, PARASITE)

    [result] = search_tmdb(conn, client, "Parasite")

    assert result["tmdb_id"] == PARASITE
    assert result["year"] == 2019
    assert result["is_watchlist"] is True
    assert result["is_watched"] is False
    assert result["is_liked"] is False


def test_add_to_watchlist_creates_film_from_tmdb(conn):
    film = add_to_watchlist(conn, tmdb_client(), PARASITE)

    assert film.title == "Parasite"
    assert film.year == 2019
    assert film.is_watchlist is True
    assert film.director == "Bong Joon-ho"
    assert film.runtime_minutes == 132
    assert find_film(conn, PARASITE) == film


def test_add_to_watchlist_keeps_existing_film(conn):
    upsert_film(conn, Film(tmdb_id=PARASITE, title="Parasite", is_watched=True, user_rating=5.0))

    film = add_to_watchlist(conn, offline_client(), PARASITE)

    assert count_films(conn) == 1
    assert film.is_watched is True
    assert film.user_rating == 5.0
    assert film.is_watchlist is True


def test_remove_from_watchlist(conn):
    add_to_watchlist(conn, tmdb_client(), PARASITE)

    film = remove_from_watchlist(conn, PARASITE)

    assert film.is_watchlist is False
    assert find_film(conn, PARASITE).is_watchlist is False


def test_remove_from_watchlist_missing(conn):
    assert remove_from_watchlist(conn, PARASITE) is None


def test_mark_watched_takes_film_off_watchlist(conn):
    client = tmdb_client()
    add_to_watchlist(conn, client, PARASITE)

    film = mark_watched(conn, client, PARASITE, rating=4.5, liked=True, watched_date="2026-12-17")

    assert film.is_watched is True
    assert film.is_watchlist is False
    assert film.user_rating == 4.5
    assert film.is_liked is True
    assert film.watched_date == "2026-12-17"
    assert count_films(conn) == 1


def test_mark_watched_keeps_date_of_film_already_watched(conn):
    client = tmdb_client()
    mark_watched(conn, client, PARASITE, rating=4.0, watched_date="2026-12-17")

    film = mark_watched(conn, client, PARASITE, liked=True)

    assert film.is_liked is True
    assert film.user_rating == 4.0
    assert film.watched_date == "2026-12-17"


def test_mark_watched_defaults_date_to_today(conn):
    film = mark_watched(conn, tmdb_client(), PARASITE)

    assert film.watched_date == date.today().isoformat()


def test_tmdb_details_tells_films_apart(conn):
    client = tmdb_client()
    add_to_watchlist(conn, client, PARASITE)

    [details] = tmdb_details(conn, client, [PARASITE])

    assert details["title"] == "Parasite"
    assert details["director"] == "Bong Joon-ho"
    assert details["cast"]
    assert details["is_watchlist"] is True
    assert details["is_liked"] is False


@pytest.mark.parametrize(
    ("key", "status", "message"),
    [
        ("", 200, "TMDB_API_KEY is not set"),
        ("bad", 401, "rejected the movies server's TMDB_API_KEY"),
        ("test-key", 503, "TMDB answered 503"),
    ],
)
def test_tmdb_failures_say_why(conn, key, status, message):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json={}))
    http_client = httpx.Client(base_url="https://api.themoviedb.org/3", transport=transport)
    client = TmdbClient(api_key=key, http_client=http_client)

    with pytest.raises(TmdbError, match=message):
        search_tmdb(conn, client, "Parasite")
