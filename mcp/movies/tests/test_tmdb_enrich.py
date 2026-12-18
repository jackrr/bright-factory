import json
from pathlib import Path

import httpx

from movies.tmdb.client import TmdbClient
from movies.tmdb.enrich import fetch_metadata

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def make_client(handler) -> TmdbClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(
        base_url="https://api.themoviedb.org/3", transport=transport
    )
    return TmdbClient(api_key="test-key", http_client=http_client)


def test_fetch_metadata():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/movie/496243":
            return httpx.Response(200, json=load_fixture("tmdb_details_parasite.json"))
        if request.url.path == "/3/movie/496243/credits":
            return httpx.Response(200, json=load_fixture("tmdb_credits_parasite.json"))
        raise AssertionError(f"unexpected request: {request.url}")

    metadata = fetch_metadata(make_client(handler), 496243)

    assert metadata.tmdb_id == 496243
    assert metadata.title == "Parasite"
    assert metadata.year == 2019
    assert metadata.genres == ["Thriller", "Drama", "Comedy"]
    assert metadata.director == "Bong Joon-ho"
    assert metadata.cast == ["Song Kang-ho", "Lee Sun-kyun", "Cho Yeo-jeong"]
    assert metadata.country == "South Korea"
    assert metadata.runtime_minutes == 132


def test_fetch_metadata_no_director_in_credits():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/movie/496243":
            return httpx.Response(200, json=load_fixture("tmdb_details_parasite.json"))
        if request.url.path == "/3/movie/496243/credits":
            return httpx.Response(200, json={"cast": [], "crew": []})
        raise AssertionError(f"unexpected request: {request.url}")

    metadata = fetch_metadata(make_client(handler), 496243)

    assert metadata.director is None
    assert metadata.cast == []
