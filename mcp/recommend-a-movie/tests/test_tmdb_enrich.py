import json
from pathlib import Path

import httpx
import pytest

from recommend_a_movie.tmdb.client import TmdbClient
from recommend_a_movie.tmdb.enrich import enrich_film

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def make_client(handler) -> TmdbClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(
        base_url="https://api.themoviedb.org/3", transport=transport
    )
    return TmdbClient(api_key="test-key", http_client=http_client)


def test_enrich_found_film():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/search/movie":
            return httpx.Response(200, json=load_fixture("tmdb_search_parasite.json"))
        if request.url.path == "/3/movie/496243":
            return httpx.Response(200, json=load_fixture("tmdb_details_parasite.json"))
        if request.url.path == "/3/movie/496243/credits":
            return httpx.Response(200, json=load_fixture("tmdb_credits_parasite.json"))
        raise AssertionError(f"unexpected request: {request.url}")

    client = make_client(handler)
    metadata = enrich_film(client, "Parasite", 2019)

    assert metadata is not None
    assert metadata.tmdb_id == 496243
    assert metadata.genres == ["Thriller", "Drama", "Comedy"]
    assert metadata.director == "Bong Joon-ho"
    assert metadata.cast == ["Song Kang-ho", "Lee Sun-kyun", "Cho Yeo-jeong"]
    assert metadata.country == "South Korea"
    assert metadata.runtime_minutes == 132


def test_enrich_not_found():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []})

    client = make_client(handler)
    metadata = enrich_film(client, "Some Obscure Film That Does Not Exist", 1900)

    assert metadata is None


def test_enrich_no_director_in_credits():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/search/movie":
            return httpx.Response(200, json=load_fixture("tmdb_search_parasite.json"))
        if request.url.path == "/3/movie/496243":
            return httpx.Response(200, json=load_fixture("tmdb_details_parasite.json"))
        if request.url.path == "/3/movie/496243/credits":
            return httpx.Response(200, json={"cast": [], "crew": []})
        raise AssertionError(f"unexpected request: {request.url}")

    client = make_client(handler)
    metadata = enrich_film(client, "Parasite", 2019)

    assert metadata is not None
    assert metadata.director is None
    assert metadata.cast == []
