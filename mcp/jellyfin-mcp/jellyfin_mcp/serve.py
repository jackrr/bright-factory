import hmac
import os
import signal
import sys

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings


class BearerToken:
    """Refuses any request whose Authorization header is not exactly the token's,
    for a server reachable beyond the socket systemd hands it."""

    def __init__(self, app, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            given = [value for key, value in scope["headers"] if key == b"authorization"]
            if len(given) != 1 or not hmac.compare_digest(given[0], self.expected):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [(b"www-authenticate", "Bearer"), (b"content-length", "0")],
                    }
                )
                await send({"type": "http.response.body", "body": b""})
                return
        await self.app(scope, receive, send)


def serve(server: MCPServer, token: str = "") -> None:
    """Serves stateless streamable HTTP at /mcp on the unix socket systemd passes in.
    Only the registry can open the socket, so the Host header goes unchecked. With a
    token, every request must carry it as a bearer token: for a server put in front of
    its socket for a client outside the tailnet, e.g. by Tailscale Funnel."""
    if os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit(f"{server.name} serves only on a socket from systemd (LISTEN_FDS=1)")
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    if token:
        app = BearerToken(app, token)
    # uvicorn re-raises SIGTERM once it has shut down: exit then, so atexit flushes spans
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    uvicorn.run(app, fd=3, log_level="warning")
