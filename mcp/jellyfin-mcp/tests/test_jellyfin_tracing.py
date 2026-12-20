import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
PARENT_ID = "b7ad6b7169203331"


def collector() -> tuple[HTTPServer, list[ExportTraceServiceRequest]]:
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(ExportTraceServiceRequest.FromString(body))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, received


@contextmanager
def served(tmp_path, env: dict[str, str]) -> Iterator[httpx.Client]:
    """The server as systemd runs it: on a listening unix socket passed as fd 3."""
    path = str(tmp_path / "jellyfin-mcp.sock")
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen()
    proc = subprocess.Popen(
        [sys.executable, "-m", "jellyfin_mcp.server"],
        stderr=subprocess.DEVNULL,
        pass_fds=sorted({3, listener.fileno()}),
        preexec_fn=lambda: os.dup2(listener.fileno(), 3),
        env={**os.environ, **env, "LISTEN_FDS": "1"},
    )
    listener.close()
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=path), base_url="http://localhost") as client:
            yield client
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def request(client: httpx.Client, method: str, params: dict, traceparent: str | None = None) -> dict:
    headers = {"Accept": "application/json, text/event-stream"}
    if traceparent:
        headers["traceparent"] = traceparent
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    for _ in range(100):
        try:
            response = client.post("/mcp", json=message, headers=headers)
            break
        except httpx.TransportError:
            time.sleep(0.1)
    response.raise_for_status()
    return response.json()["result"]


def spans(received: list[ExportTraceServiceRequest], name: str) -> list:
    return sorted(
        (
            span
            for request in received
            for resource in request.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
            if span.name == name
        ),
        key=lambda s: s.start_time_unix_nano,
    )


def test_each_tool_call_is_a_span_under_its_traceparent_header(tmp_path):
    server, received = collector()
    env = {
        "JELLYFIN_URL": "",
        "JELLYFIN_API_KEY": "",
        "JELLYFIN_USER": "jack",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{server.server_address[1]}/v1/traces",
        "OTEL_SERVICE_NAME": "jellyfin-mcp",
    }
    with served(tmp_path, env) as client:
        tools = request(client, "tools/list", {})
        result = request(
            client, "tools/call", {"name": "list_playlists", "arguments": {}}, f"00-{TRACE_ID}-{PARENT_ID}-01"
        )
    server.shutdown()

    assert {t["name"] for t in tools["tools"]} == {
        "search_albums", "search_tracks", "get_album", "list_playlists", "get_playlist",
        "create_playlist", "add_to_playlist", "remove_from_playlist", "list_tags",
        "update_tags", "scan_library", "link_album", "unlink_album",
    }
    assert result["isError"], result
    assert "JELLYFIN_URL and JELLYFIN_API_KEY" in result["content"][0]["text"]
    [call] = spans(received, "tools/call list_playlists")
    assert call.trace_id.hex() == TRACE_ID
    assert call.parent_span_id.hex() == PARENT_ID
    attrs = {a.key: a.value.string_value for a in call.attributes}
    assert json.loads(attrs["input.value"]) == {}
    assert json.loads(attrs["output.value"]) == result


def test_secrets_come_from_systemd_credentials_first(tmp_path, monkeypatch):
    from jellyfin_mcp.config import load_config

    (tmp_path / "JELLYFIN_API_KEY").write_text("from-credential\n")
    monkeypatch.setenv("JELLYFIN_API_KEY", "from-env")
    assert load_config().api_key == "from-env"
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    assert load_config().api_key == "from-credential"
