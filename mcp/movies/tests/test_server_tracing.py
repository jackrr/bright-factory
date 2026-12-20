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
    path = str(tmp_path / "movies.sock")
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen()
    proc = subprocess.Popen(
        [sys.executable, "-m", "movies.server"],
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


def call(client: httpx.Client, tool: str, arguments: dict, traceparent: str | None = None) -> dict:
    headers = {"Accept": "application/json, text/event-stream"}
    if traceparent:
        headers["traceparent"] = traceparent
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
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
        "MOVIES_DB_PATH": str(tmp_path / "movies.db"),
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{server.server_address[1]}/v1/traces",
        "OTEL_SERVICE_NAME": "movies",
    }
    with served(tmp_path, env) as client:
        first = call(client, "search_movies", {"genre": "Horror"}, f"00-{TRACE_ID}-1111111111111111-01")
        call(client, "search_movies", {}, f"00-{TRACE_ID}-2222222222222222-01")
    server.shutdown()

    assert not first.get("isError"), first
    calls = spans(received, "tools/call search_movies")
    assert [c.parent_span_id.hex() for c in calls] == ["1111111111111111", "2222222222222222"]
    assert {c.trace_id.hex() for c in calls} == {TRACE_ID}
    attrs = {a.key: a.value.string_value for a in calls[0].attributes}
    assert json.loads(attrs["input.value"]) == {"genre": "Horror"}
    assert json.loads(attrs["output.value"]) == first


def test_a_crashed_tool_call_records_its_exception(tmp_path):
    server, received = collector()
    env = {
        "MOVIES_DB_PATH": str(tmp_path),
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{server.server_address[1]}/v1/traces",
    }
    with served(tmp_path, env) as client:
        result = call(client, "search_movies", {})
    server.shutdown()

    assert result["isError"]
    [span] = spans(received, "tools/call search_movies")
    [event] = [e for e in span.events if e.name == "exception"]
    attrs = {a.key: a.value.string_value for a in event.attributes}
    assert attrs["exception.type"] == "sqlite3.OperationalError"
    assert "unable to open database file" in span.status.message


def test_secrets_come_from_systemd_credentials_first(tmp_path, monkeypatch):
    from movies.config import load_config

    (tmp_path / "TMDB_API_KEY").write_text("from-credential\n")
    monkeypatch.setenv("TMDB_API_KEY", "from-env")
    assert load_config().tmdb_api_key == "from-env"
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    assert load_config().tmdb_api_key == "from-credential"
