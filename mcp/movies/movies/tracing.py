import atexit
import os

from opentelemetry import context, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


def setup() -> None:
    """Exports the MCP SDK's request spans when given an OTLP endpoint, under the
    agent session's trace when given its TRACEPARENT. The registry passes both."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        return
    provider = TracerProvider(resource=Resource.create())
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    atexit.register(provider.shutdown)
    if traceparent := os.environ.get("TRACEPARENT"):
        context.attach(TraceContextTextMapPropagator().extract({"traceparent": traceparent}))
