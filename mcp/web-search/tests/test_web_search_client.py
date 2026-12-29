import httpx
import pytest

from web_search.client import BraveSearchClient, SearchError


class FakeBrave:
    def __init__(self, handler):
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def client(self, api_key: str = "brave-key") -> BraveSearchClient:
        return BraveSearchClient(
            api_key,
            http_client=httpx.Client(transport=httpx.MockTransport(self._handle)),
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def test_search_sends_key_query_and_normalizes_results():
    def handler(request):
        assert request.url.scheme == "https"
        assert request.url.host == "api.search.brave.com"
        assert request.url.path == "/res/v1/web/search"
        assert dict(request.url.params) == {"q": "rust mcp", "count": "3"}
        assert request.headers["Accept"] == "application/json"
        assert request.headers["X-Subscription-Token"] == "brave-key"
        return httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {
                            "title": "Rust",
                            "url": "https://www.rust-lang.org/",
                            "description": "A language empowering everyone.",
                            "age": "1 day ago",
                            "profile": {"name": "rust-lang.org"},
                        },
                        {
                            "title": "MCP",
                            "url": "https://modelcontextprotocol.io/",
                            "description": "An open protocol.",
                        },
                    ]
                }
            },
        )

    fake = FakeBrave(handler)
    results = fake.client().search("rust mcp", count=3)

    assert results == [
        {
            "title": "Rust",
            "url": "https://www.rust-lang.org/",
            "snippet": "A language empowering everyone.",
        },
        {
            "title": "MCP",
            "url": "https://modelcontextprotocol.io/",
            "snippet": "An open protocol.",
        },
    ]
    assert len(fake.requests) == 1


def test_empty_result_payload_returns_no_results():
    fake = FakeBrave(lambda _: httpx.Response(200, json={"type": "search"}))
    assert fake.client().search("nothing") == []


def test_provider_http_error_becomes_a_search_error():
    fake = FakeBrave(lambda _: httpx.Response(429, text="rate limited"))
    with pytest.raises(SearchError, match="429.*rate limited"):
        fake.client().search("news")


def test_unreachable_provider_becomes_a_search_error():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    fake = FakeBrave(handler)
    with pytest.raises(SearchError, match="Brave Search is unreachable: ConnectError"):
        fake.client().search("news")


def test_invalid_json_becomes_a_search_error():
    fake = FakeBrave(lambda _: httpx.Response(200, text="not json"))
    with pytest.raises(SearchError, match="invalid response"):
        fake.client().search("news")


def test_missing_key_fails_before_any_request():
    fake = FakeBrave(lambda _: httpx.Response(200, json={}))
    with pytest.raises(SearchError, match="BRAVE_SEARCH_API_KEY"):
        fake.client(api_key="").search("news")
    assert fake.requests == []
