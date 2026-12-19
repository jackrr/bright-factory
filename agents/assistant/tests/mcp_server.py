import os
import sys

from mcp.server.mcpserver import MCPServer

server = MCPServer("echo")


@server.tool(name=sys.argv[1])
def echo(text: str) -> str:
    """Echo text back in capitals, with the TRACEPARENT the server was started with."""
    return f"{text.upper()} {os.environ.get('TRACEPARENT', '-')}"


if __name__ == "__main__":
    server.run()
