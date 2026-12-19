import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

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


def rpc(id: int | None, method: str, params: dict) -> str:
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if id is not None:
        message["id"] = id
    return json.dumps(message) + "\n"


def test_tool_calls_are_spans_under_the_given_traceparent(tmp_path):
    server, received = collector()
    port = server.server_address[1]
    requests = "".join(
        [
            rpc(1, "initialize", {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            }),
            rpc(None, "notifications/initialized", {}),
            rpc(2, "tools/call", {"name": "search_movies", "arguments": {"genre": "Horror"}}),
        ]
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "movies.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={
            **os.environ,
            "MOVIES_DB_PATH": str(tmp_path / "movies.db"),
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{port}/v1/traces",
            "OTEL_SERVICE_NAME": "movies",
            "TRACEPARENT": f"00-{TRACE_ID}-{PARENT_ID}-01",
        },
    )
    proc.stdin.write(requests)
    proc.stdin.flush()
    replies = [json.loads(proc.stdout.readline()) for _ in range(2)]
    proc.stdin.close()
    proc.wait(timeout=10)
    server.shutdown()

    assert not replies[1]["result"].get("isError"), replies[1]
    spans = [
        span
        for request in received
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]
    [call] = [s for s in spans if s.name == "tools/call search_movies"]
    assert call.trace_id.hex() == TRACE_ID
    assert call.parent_span_id.hex() == PARENT_ID
    attrs = {a.key: a.value.string_value for a in call.attributes}
    assert json.loads(attrs["input.value"]) == {"genre": "Horror"}
    assert json.loads(attrs["output.value"]) == replies[1]["result"]


def test_each_request_follows_the_traceparent_file(tmp_path):
    server, received = collector()
    port = server.server_address[1]
    trace_file = tmp_path / "traceparent"
    trace_file.write_text(f"00-{TRACE_ID}-{PARENT_ID}-01")
    proc = subprocess.Popen(
        [sys.executable, "-m", "movies.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={
            **os.environ,
            "MOVIES_DB_PATH": str(tmp_path / "movies.db"),
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{port}/v1/traces",
            "TRACEPARENT": f"00-{TRACE_ID}-{PARENT_ID}-01",
            "BRIGHT_TRACEPARENT_FILE": str(trace_file),
        },
    )

    def call(id: int, parent: str) -> None:
        trace_file.write_text(f"00-{TRACE_ID}-{parent}-01")
        proc.stdin.write(rpc(id, "tools/call", {"name": "search_movies", "arguments": {}}))
        proc.stdin.flush()
        proc.stdout.readline()

    proc.stdin.write(
        rpc(1, "initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        })
        + rpc(None, "notifications/initialized", {})
    )
    proc.stdin.flush()
    proc.stdout.readline()
    call(2, "1111111111111111")
    call(3, "2222222222222222")
    proc.stdin.close()
    proc.wait(timeout=10)
    server.shutdown()

    calls = sorted(
        (
            span
            for request in received
            for resource in request.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
            if span.name == "tools/call search_movies"
        ),
        key=lambda s: s.start_time_unix_nano,
    )
    assert [c.parent_span_id.hex() for c in calls] == ["1111111111111111", "2222222222222222"]
    assert {c.trace_id.hex() for c in calls} == {TRACE_ID}


def test_a_crashed_tool_call_records_its_exception(tmp_path):
    server, received = collector()
    port = server.server_address[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "movies.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env={
            **os.environ,
            "MOVIES_DB_PATH": str(tmp_path),
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{port}/v1/traces",
        },
    )
    proc.stdin.write(
        rpc(1, "initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        })
        + rpc(None, "notifications/initialized", {})
        + rpc(2, "tools/call", {"name": "search_movies", "arguments": {}})
    )
    proc.stdin.flush()
    replies = [json.loads(proc.stdout.readline()) for _ in range(2)]
    proc.stdin.close()
    proc.wait(timeout=10)
    server.shutdown()

    assert replies[1]["result"]["isError"]
    [call] = [
        span
        for request in received
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
        if span.name == "tools/call search_movies"
    ]
    [event] = [e for e in call.events if e.name == "exception"]
    attrs = {a.key: a.value.string_value for a in event.attributes}
    assert attrs["exception.type"] == "sqlite3.OperationalError"
    assert "unable to open database file" in call.status.message
