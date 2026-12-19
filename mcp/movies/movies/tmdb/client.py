from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

BASE_URL = "https://api.themoviedb.org/3"


class TmdbError(ToolError):
    """A TMDB request failed; the message says why, for the agent to read."""


class TmdbClient:
    def __init__(self, api_key: str, http_client: httpx.Client | None = None):
        self._api_key = api_key
        self._client = http_client or httpx.Client(base_url=BASE_URL, timeout=10.0)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self._api_key:
            raise TmdbError("TMDB_API_KEY is not set in the movies server's environment")
        params = dict(params or {})
        params["api_key"] = self._api_key
        try:
            response = self._client.get(path, params=params)
        except httpx.RequestError as e:
            raise TmdbError(f"TMDB is unreachable: {type(e).__name__}: {e}") from e
        if response.status_code == 401:
            raise TmdbError("TMDB rejected the movies server's TMDB_API_KEY (401)")
        if response.is_error:
            raise TmdbError(f"TMDB answered {response.status_code} for {path}: {response.text[:200]}")
        return response.json()

    def search_movies(self, title: str, year: int | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": title}
        if year is not None:
            params["year"] = year
        return self._get("/search/movie", params).get("results") or []

    def get_movie_details(self, tmdb_id: int) -> dict[str, Any]:
        return self._get(f"/movie/{tmdb_id}")

    def get_movie_credits(self, tmdb_id: int) -> dict[str, Any]:
        return self._get(f"/movie/{tmdb_id}/credits")
