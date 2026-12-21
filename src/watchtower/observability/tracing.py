from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from typing import Any

from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_lock = Lock()
_configured = False
_tracer = trace.get_tracer("watchtower")


def configure_tracing(endpoint: str | None) -> None:
    global _configured, _tracer
    with _lock:
        if _configured:
            return
        provider = TracerProvider(resource=Resource.create({"service.name": "watchtower"}))
        if endpoint:
            normalized = endpoint.rstrip("/")
            if not normalized.endswith("/v1/traces"):
                normalized += "/v1/traces"
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=normalized)))
        try:
            trace.set_tracer_provider(provider)
        except RuntimeError:
            pass
        propagate.set_global_textmap(TraceContextTextMapPropagator())
        _tracer = trace.get_tracer("watchtower")
        _configured = True


def create_run_traceparent(
    run_id: str,
    tenant_id: str,
    incoming: dict[str, str],
) -> str | None:
    parent_context = propagate.extract(incoming)
    carrier: dict[str, str] = {}
    with _tracer.start_as_current_span(
        "run",
        context=parent_context,
        kind=SpanKind.INTERNAL,
    ) as span:
        span.set_attribute("watchtower.run_id", run_id)
        span.set_attribute("watchtower.tenant_id", tenant_id)
        propagate.inject(carrier)
    return carrier.get("traceparent")


@contextmanager
def step_span(
    traceparent: str | None,
    *,
    action: str,
    run_id: str,
    tenant_id: str,
    step_index: int,
    provider: str | None,
    model: str | None,
) -> Iterator[Any]:
    context = propagate.extract({"traceparent": traceparent}) if traceparent else None
    with _tracer.start_as_current_span(
        f"step.{action}",
        context=context,
        kind=SpanKind.INTERNAL,
    ) as span:
        span.set_attribute("watchtower.run_id", run_id)
        span.set_attribute("watchtower.tenant_id", tenant_id)
        span.set_attribute("watchtower.step_index", step_index)
        if provider is not None:
            span.set_attribute("watchtower.provider", provider)
        if model is not None:
            span.set_attribute("watchtower.model", model)
        try:
            yield span
        except Exception as error:
            span.set_attribute("watchtower.error_class", type(error).__name__)
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR))
            raise
