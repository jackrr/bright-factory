import asyncio

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from jellyfin_mcp.config import load_config
from jellyfin_mcp.serve import BearerToken


def call(token: str | None, headers: dict | None = None) -> httpx.Response:
    """A tools/list request as a client sends it, to a server guarded by the token."""
    server = MCPServer("auth-test")

    @server.tool()
    def ping() -> str:
        return "pong"

    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    if token is not None:
        app = BearerToken(app, token)

    async def go():
        async with server.session_manager.run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={"Accept": "application/json, text/event-stream", **(headers or {})},
                )

    return asyncio.run(go())


def test_a_request_without_the_token_is_refused():
    response = call("secret")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_a_wrong_token_is_refused():
    response = call("secret", {"Authorization": "Bearer wrong"})

    assert response.status_code == 401


def test_two_authorization_headers_are_refused():
    reached = []

    async def app(scope, receive, send):
        reached.append(scope)

    async def send(message):
        pass

    scope = {
        "type": "http",
        "headers": [(b"authorization", b"Bearer secret"), (b"authorization", b"Bearer secret")],
    }
    asyncio.run(BearerToken(app, "secret")(scope, None, send))

    assert not reached


def test_the_token_lets_the_request_through():
    response = call("secret", {"Authorization": "Bearer secret"})

    assert response.status_code == 200
    assert [tool["name"] for tool in response.json()["result"]["tools"]] == ["ping"]


def test_without_a_token_nothing_is_refused():
    response = call(None)

    assert response.status_code == 200


def test_the_token_comes_from_systemd_credentials_first(tmp_path, monkeypatch):
    (tmp_path / "MCP_TOKEN").write_text("from-credential\n")
    monkeypatch.setenv("MCP_TOKEN", "from-env")
    assert load_config().token == "from-env"
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    assert load_config().token == "from-credential"
    monkeypatch.delenv("MCP_TOKEN")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    assert load_config().token == ""