import os
import signal
import sys

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings


def serve(server: MCPServer) -> None:
    """Serves stateless streamable HTTP at /mcp on the unix socket systemd passes in.
    Only the registry can open the socket, so the Host header goes unchecked."""
    if os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit(f"{server.name} serves only on a socket from systemd (LISTEN_FDS=1)")
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    # uvicorn re-raises SIGTERM once it has shut down: exit then, so atexit flushes spans
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    uvicorn.run(app, fd=3, log_level="warning")
