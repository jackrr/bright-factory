import sqlite3
import zipfile
from pathlib import Path

import httpx
import pytest

from recommend_a_movie.storage.db import SCHEMA
from recommend_a_movie.storage.repository import Film, count_films, upsert_film
from recommend_a_movie.tmdb.client import TmdbClient
from recommend_a_movie.tools import refresh_user_data, search_movies

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute(SCHEMA)
    connection.commit()
    yield connection
    connection.close()


@pytest.fixture
def export_zip(tmp_path) -> Path:
    zip_path = tmp_path / "export.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.write(FIXTURES / "watched.csv", "watched.csv")
        zf.write(FIXTURES / "watchlist.csv", "watchlist.csv")
        zf.write(FIXTURES / "ratings.csv", "ratings.csv")
        zf.write(FIXTURES / "diary.csv", "diary.csv")
        zf.write(FIXTURES / "likes" / "films.csv", "likes/films.csv")
    return zip_path


def stub_tmdb_client() -> TmdbClient:
    def handler(request: httpx.Request) -> httpx.Response:
        # No matches for anything: keeps refresh_user_data exercising the
        # "no TMDB match" branch without needing real network access.
        if request.url.path == "/3/search/movie":
            return httpx.Response(200, json={"results": []})
        raise AssertionError(f"unexpected request: {request.url}")

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="https://api.themoviedb.org/3", transport=transport)
    return TmdbClient(api_key="test-key", http_client=http_client)


def test_refresh_populates_cache_when_empty(conn, export_zip):
    tmdb_client = stub_tmdb_client()

    result = refresh_user_data(conn, export_zip, tmdb_client)

    assert result["refreshed"] is True
    assert result["film_count"] == 6
    assert count_films(conn) == 6


def test_refresh_skips_when_cache_populated(conn, export_zip):
    upsert_film(conn, Film(letterboxd_uri="existing", title="Existing Film"))
    tmdb_client = stub_tmdb_client()

    result = refresh_user_data(conn, export_zip, tmdb_client)

    assert result["refreshed"] is False
    assert count_films(conn) == 1


def test_refresh_force_reimports_even_when_populated(conn, export_zip):
    upsert_film(conn, Film(letterboxd_uri="existing", title="Existing Film"))
    tmdb_client = stub_tmdb_client()

    result = refresh_user_data(conn, export_zip, tmdb_client, force=True)

    assert result["refreshed"] is True
    assert count_films(conn) == 7


def test_search_movies_triggers_refresh_when_cache_empty(conn, export_zip):
    tmdb_client = stub_tmdb_client()

    results = search_movies(conn, export_zip, tmdb_client, is_watchlist=True)

    assert count_films(conn) == 6
    assert {f.letterboxd_uri for f in results} == {
        "https://boxd.it/hNVe",
        "https://boxd.it/2ab2",
    }


def test_search_movies_filters_by_liked(conn, export_zip):
    tmdb_client = stub_tmdb_client()

    results = search_movies(conn, export_zip, tmdb_client, is_liked=True)

    assert {f.title for f in results} == {"Parasite", "Get Out"}
