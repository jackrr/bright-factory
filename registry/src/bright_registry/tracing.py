"""OTel spans for sessions. Each session is one trace: its id is the session's
trace_id, and its root span, the create_agent span, has an id derived from it, so any
span of the session can be parented without storing span ids."""

import secrets
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

from bright_protocol import Session
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.trace import Link, NonRecordingSpan, Span, SpanContext, SpanKind, TraceFlags
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

tracer = trace.get_tracer("bright_registry")

_ids: ContextVar[tuple[int | None, int | None]] = ContextVar("ids", default=(None, None))


class _IdGenerator(RandomIdGenerator):
    """Random ids, unless a span is started with ids of our choosing."""

    def generate_trace_id(self) -> int:
        return _ids.get()[0] or super().generate_trace_id()

    def generate_span_id(self) -> int:
        return _ids.get()[1] or super().generate_span_id()


def provider(project: str = "bright-factory") -> TracerProvider:
    """A provider that can start spans with chosen ids. Phoenix files spans under
    the openinference.project.name resource attribute."""
    return TracerProvider(
        resource=Resource.create(
            {"service.name": "bright-registry", "openinference.project.name": project}
        ),
        id_generator=_IdGenerator(),
    )


def setup(endpoint: str, project: str) -> TracerProvider:
    p = provider(project)
    p.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(p)
    return p


def new_trace_id() -> str:
    return secrets.token_hex(16)


def root_span_id(trace_id: str) -> int:
    return int(trace_id[16:], 16) or 1


def question_span_id(question_id: str) -> int:
    return uuid.UUID(question_id).int >> 64 or 1


def remote(trace_id: str | None, span_id: int) -> Context:
    """A context whose parent is the span span_id of trace trace_id."""
    if trace_id is None:
        return Context()
    span = NonRecordingSpan(
        SpanContext(int(trace_id, 16), span_id, True, TraceFlags(TraceFlags.SAMPLED))
    )
    return trace.set_span_in_context(span, Context())


def session_root(trace_id: str | None) -> Context:
    return remote(trace_id, root_span_id(trace_id) if trace_id else 0)


def in_trace(trace_id: str | None) -> bool:
    """The current span belongs to trace trace_id."""
    sc = trace.get_current_span().get_span_context()
    return sc.is_valid and trace.format_trace_id(sc.trace_id) == trace_id


def current_links() -> list[Link]:
    sc = trace.get_current_span().get_span_context()
    return [Link(sc)] if sc.is_valid else []


def traceparent(ctx: Context) -> str | None:
    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier, context=ctx)
    return carrier.get("traceparent")


def start(
    name: str,
    parent: Context,
    *,
    trace_id: str | None = None,
    span_id: int | None = None,
    links: Sequence[Link] = (),
    kind: SpanKind = SpanKind.INTERNAL,
    attributes: dict | None = None,
) -> Span:
    """trace_id only takes effect for a root span: a parent's trace id wins."""
    token = _ids.set((trace_id and int(trace_id, 16), span_id))
    try:
        return tracer.start_span(
            name, context=parent, kind=kind, links=links, attributes=attributes
        )
    finally:
        _ids.reset(token)


@contextmanager
def span(name: str, parent: Context, **kwargs) -> Iterator[Span]:
    with trace.use_span(start(name, parent, **kwargs), end_on_exit=True) as s:
        yield s


def session_attributes(s: Session) -> dict:
    """GenAI agent attributes, plus OpenInference's session.id for Phoenix's sessions view."""
    attrs = {
        "session.id": s.id,
        "gen_ai.agent.id": s.id,
        "gen_ai.agent.name": s.harness,
        "gen_ai.conversation.id": s.id,
        "gen_ai.request.model": s.model,
        "bright.session.parent_id": s.parent_id,
        "bright.session.origin": s.origin.root,
        "bright.session.sandbox": s.sandbox,
    }
    return {k: v for k, v in attrs.items() if v is not None}


def start_session(s: Session) -> None:
    """Records the session's root span. When a span spawned the session, the root
    links back to it and the spawning span notes the new session."""
    links = current_links()
    trace.get_current_span().add_event(
        "session created", {"session.id": s.id, "bright.session.trace_id": s.trace_id}
    )
    start(
        f"create_agent {s.harness}",
        Context(),
        trace_id=s.trace_id,
        span_id=root_span_id(s.trace_id),
        links=links,
        attributes={
            **session_attributes(s),
            "gen_ai.operation.name": "create_agent",
            "openinference.span.kind": "AGENT",
        },
    ).end()
