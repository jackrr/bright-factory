import json
import zipfile
from pathlib import Path

import httpx
import pytest

from movies.storage.db import connect
from movies.storage.repository import Film, count_films, find_by_tmdb_id, upsert_film
from movies.tmdb.client import TmdbClient
from movies.tools import (
    add_to_watchlist,
    import_letterboxd_export,
    mark_watched,
    remove_from_watchlist,
    search_movies,
    search_tmdb,
)

FIXTURES = Path(__file__).parent / "fixtures"
PARASITE = 496243


@pytest.fixture
def conn():
    connection = connect(":memory:")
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


def make_client(handler) -> TmdbClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="https://api.themoviedb.org/3", transport=transport)
    return TmdbClient(api_key="test-key", http_client=http_client)


def stub_tmdb_client() -> TmdbClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/search/movie":
            return httpx.Response(200, json={"results": []})
        raise AssertionError(f"unexpected request: {request.url}")

    return make_client(handler)


def parasite_tmdb_client() -> TmdbClient:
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

    return make_client(handler)


def test_import_populates_library_when_empty(conn, export_zip):
    result = import_letterboxd_export(conn, export_zip, stub_tmdb_client())

    assert result["imported"] is True
    assert result["film_count"] == 6
    assert count_films(conn) == 6


def test_import_skips_when_library_populated(conn, export_zip):
    upsert_film(conn, Film(letterboxd_uri="existing", title="Existing Film"))

    result = import_letterboxd_export(conn, export_zip, stub_tmdb_client())

    assert result["imported"] is False
    assert count_films(conn) == 1


def test_import_force_reimports_even_when_populated(conn, export_zip):
    upsert_film(conn, Film(letterboxd_uri="existing", title="Existing Film"))

    result = import_letterboxd_export(conn, export_zip, stub_tmdb_client(), force=True)

    assert result["imported"] is True
    assert count_films(conn) == 7


def test_search_movies_imports_when_library_empty(conn, export_zip):
    results = search_movies(conn, export_zip, stub_tmdb_client(), is_watchlist=True)

    assert count_films(conn) == 6
    assert {f.letterboxd_uri for f in results} == {
        "https://boxd.it/hNVe",
        "https://boxd.it/2ab2",
    }


def test_search_movies_without_export_returns_empty(conn, tmp_path):
    assert search_movies(conn, tmp_path / "missing.zip", stub_tmdb_client()) == []


def test_search_movies_filters_by_liked(conn, export_zip):
    results = search_movies(conn, export_zip, stub_tmdb_client(), is_liked=True)

    assert {f.title for f in results} == {"Parasite", "Get Out"}


def test_search_tmdb_marks_library_status(conn):
    client = parasite_tmdb_client()
    add_to_watchlist(conn, client, PARASITE)

    [result] = search_tmdb(conn, client, "Parasite")

    assert result["tmdb_id"] == PARASITE
    assert result["year"] == 2019
    assert result["is_watchlist"] is True
    assert result["is_watched"] is False


def test_add_to_watchlist_creates_film_from_tmdb(conn):
    film = add_to_watchlist(conn, parasite_tmdb_client(), PARASITE)

    assert film.title == "Parasite"
    assert film.year == 2019
    assert film.is_watchlist is True
    assert film.director == "Bong Joon-ho"
    assert film.runtime_minutes == 132
    assert film.letterboxd_uri is None


def test_add_to_watchlist_reuses_imported_film(conn):
    upsert_film(
        conn,
        Film(letterboxd_uri="https://boxd.it/x", title="Parasite", tmdb_id=PARASITE, is_watched=True),
    )

    film = add_to_watchlist(conn, stub_tmdb_client(), PARASITE)

    assert count_films(conn) == 1
    assert film.letterboxd_uri == "https://boxd.it/x"
    assert film.is_watched is True
    assert film.is_watchlist is True


def test_remove_from_watchlist(conn):
    add_to_watchlist(conn, parasite_tmdb_client(), PARASITE)

    film = remove_from_watchlist(conn, PARASITE)

    assert film.is_watchlist is False
    assert find_by_tmdb_id(conn, PARASITE).is_watchlist is False


def test_remove_from_watchlist_missing(conn):
    assert remove_from_watchlist(conn, PARASITE) is None


def test_mark_watched_takes_film_off_watchlist(conn):
    client = parasite_tmdb_client()
    add_to_watchlist(conn, client, PARASITE)

    film = mark_watched(conn, client, PARASITE, rating=4.5, liked=True, watched_date="2026-12-17")

    assert film.is_watched is True
    assert film.is_watchlist is False
    assert film.user_rating == 4.5
    assert film.is_liked is True
    assert film.watched_date == "2026-12-17"
    assert count_films(conn) == 1
