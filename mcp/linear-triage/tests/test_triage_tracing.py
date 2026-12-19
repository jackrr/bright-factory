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


def test_tool_calls_are_spans_under_the_given_traceparent():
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
            rpc(2, "tools/list", {}),
            rpc(3, "tools/call", {"name": "list_projects", "arguments": {}}),
        ]
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "linear_triage.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={
            **os.environ,
            "LINEAR_CLIENT_ID": "",
            "LINEAR_CLIENT_SECRET": "",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{port}/v1/traces",
            "OTEL_SERVICE_NAME": "linear-triage",
            "TRACEPARENT": f"00-{TRACE_ID}-{PARENT_ID}-01",
        },
    )
    proc.stdin.write(requests)
    proc.stdin.flush()
    replies = [json.loads(proc.stdout.readline()) for _ in range(3)]
    proc.stdin.close()
    proc.wait(timeout=10)
    server.shutdown()

    assert {t["name"] for t in replies[1]["result"]["tools"]} == {
        "list_projects", "add_todo", "update_todo", "complete_todo", "search_todos", "get_todos"
    }
    assert replies[2]["result"]["isError"], replies[2]
    assert "LINEAR_CLIENT_ID and LINEAR_CLIENT_SECRET" in replies[2]["result"]["content"][0]["text"]
    spans = [
        span
        for request in received
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]
    [call] = [s for s in spans if s.name == "tools/call list_projects"]
    assert call.trace_id.hex() == TRACE_ID
    assert call.parent_span_id.hex() == PARENT_ID
    attrs = {a.key: a.value.string_value for a in call.attributes}
    assert json.loads(attrs["input.value"]) == {}
    assert json.loads(attrs["output.value"]) == replies[2]["result"]
