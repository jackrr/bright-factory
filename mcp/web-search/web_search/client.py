import httpx
from mcp.server.mcpserver.exceptions import ToolError

BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"


class SearchError(ToolError):
    """A Brave Search request failed; the message says why, for the agent to read."""


class BraveSearchClient:
    """Searches the web with Brave's Search API."""

    def __init__(self, api_key: str, http_client: httpx.Client | None = None):
        self._api_key = api_key
        self._client = http_client or httpx.Client(timeout=15.0)

    def search(self, query: str, count: int = 5) -> list[dict]:
        if not self._api_key:
            raise SearchError(
                "BRAVE_SEARCH_API_KEY is not set in the web-search server's environment"
            )
        try:
            response = self._client.get(
                BRAVE_SEARCH_URL,
                params={"q": query, "count": count},
                headers={
                    "Accept": "application/json",
                    "X-Subscription-Token": self._api_key,
                },
            )
        except httpx.RequestError as e:
            raise SearchError(f"Brave Search is unreachable: {type(e).__name__}: {e}") from e
        if response.is_error:
            raise SearchError(
                f"Brave Search answered {response.status_code}: {response.text[:200]}"
            )
        try:
            body = response.json()
        except ValueError as e:
            raise SearchError(
                f"Brave Search returned an invalid response: {response.text[:200]}"
            ) from e
        if not isinstance(body, dict):
            raise SearchError(f"Brave Search returned an unexpected response: {response.text[:200]}")
        results = (body.get("web") or {}).get("results") or []
        return [
            {
                "title": result.get("title", ""),
                "url": result.get("url", ""),
                "snippet": result.get("description", ""),
            }
            for result in results
            if isinstance(result, dict)
        ]
