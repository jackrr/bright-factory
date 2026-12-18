from typing import Any

import httpx

BASE_URL = "https://api.themoviedb.org/3"


class TmdbClient:
    def __init__(self, api_key: str, http_client: httpx.Client | None = None):
        self._api_key = api_key
        self._client = http_client or httpx.Client(base_url=BASE_URL, timeout=10.0)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(params or {})
        params["api_key"] = self._api_key
        response = self._client.get(path, params=params)
        response.raise_for_status()
        return response.json()

    def search_movies(self, title: str, year: int | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": title}
        if year is not None:
            params["year"] = year
        return self._get("/search/movie", params).get("results") or []

    def search_movie(self, title: str, year: int | None = None) -> dict[str, Any] | None:
        results = self.search_movies(title, year)
        return results[0] if results else None

    def get_movie_details(self, tmdb_id: int) -> dict[str, Any]:
        return self._get(f"/movie/{tmdb_id}")

    def get_movie_credits(self, tmdb_id: int) -> dict[str, Any]:
        return self._get(f"/movie/{tmdb_id}/credits")
