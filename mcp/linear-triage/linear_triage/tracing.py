import atexit
import json
import logging
import os
from typing import Any

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from opentelemetry import context, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import BaseModel


def setup(server: MCPServer) -> None:
    """Exports the MCP SDK's request spans when given an OTLP endpoint, under the
    agent session's trace when given its TRACEPARENT. The registry passes both."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        return
    provider = TracerProvider(resource=Resource.create())
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    atexit.register(provider.shutdown)
    if traceparent := os.environ.get("TRACEPARENT"):
        context.attach(_extract(traceparent))
    server.middleware.insert(0, _follow_agent)
    server.middleware.append(_record_tool_io)
    logging.getLogger("mcp.server.mcpserver").addHandler(_RecordException())


class _RecordException(logging.Handler):
    """The SDK hides a crashed tool's exception from the client and only logs it:
    put it on the tools/call span too."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.exc_info and record.exc_info[1]:
            exc = record.exc_info[1].__cause__ or record.exc_info[1]
            span = trace.get_current_span()
            span.record_exception(exc)
            span.set_status(trace.StatusCode.ERROR, f"{type(exc).__name__}: {exc}")


async def _follow_agent(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
    """Files each request under the span the registry says the agent is in now, e.g.
    the tool call that made it, read from BRIGHT_TRACEPARENT_FILE."""
    try:
        with open(os.environ["BRIGHT_TRACEPARENT_FILE"]) as f:
            token = context.attach(_extract(f.read().strip()))
    except (KeyError, OSError):
        return await call_next(ctx)
    try:
        return await call_next(ctx)
    finally:
        context.detach(token)


def _extract(traceparent: str) -> context.Context:
    return TraceContextTextMapPropagator().extract({"traceparent": traceparent})


async def _record_tool_io(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
    """Puts each tool call's arguments and result on the SDK's tools/call span."""
    if ctx.method != "tools/call":
        return await call_next(ctx)
    span = trace.get_current_span()
    span.set_attribute("openinference.span.kind", "TOOL")
    span.set_attribute("input.value", _json((ctx.params or {}).get("arguments") or {}))
    span.set_attribute("input.mime_type", "application/json")
    result = await call_next(ctx)
    span.set_attribute("output.value", _json(result))
    span.set_attribute("output.mime_type", "application/json")
    return result


def _json(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", by_alias=True, exclude_none=True)
    return json.dumps(value, default=str)
