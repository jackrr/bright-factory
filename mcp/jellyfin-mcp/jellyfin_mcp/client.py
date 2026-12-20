from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError


class JellyfinError(ToolError):
    """A Jellyfin request failed; the message says why, for the agent to read."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class JellyfinClient:
    """Talks to Jellyfin's REST API with an API key."""

    def __init__(self, url: str, api_key: str, http_client: httpx.Client | None = None):
        self._url = url
        self._api_key = api_key
        self._client = http_client or httpx.Client(timeout=30.0)

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        if not (self._url and self._api_key):
            raise JellyfinError(
                "JELLYFIN_URL and JELLYFIN_API_KEY are not set in the jellyfin-mcp server's environment"
            )
        params = {k: _param(v) for k, v in (params or {}).items() if v is not None}
        try:
            response = self._client.request(
                method,
                self._url + path,
                params=params,
                json=json,
                headers={"Authorization": f'MediaBrowser Token="{self._api_key}"'},
            )
        except httpx.RequestError as e:
            raise JellyfinError(f"Jellyfin is unreachable: {type(e).__name__}: {e}") from e
        if response.status_code == 401:
            raise JellyfinError("Jellyfin rejected the API key (401)")
        if response.is_error:
            raise JellyfinError(
                f"Jellyfin answered {response.status_code} to {method} {path}: {response.text[:200]}",
                response.status_code,
            )
        if not response.content:
            return None
        return response.json()

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params)


def _param(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ",".join(str(v) for v in value)
    return str(value)
