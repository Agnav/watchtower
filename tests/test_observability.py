import json
import logging
from pathlib import Path
from uuid import uuid4

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import generate_latest

from watchtower.observability.logging import JsonFormatter
from watchtower.observability.metrics import (
    create_registry,
    increment,
    set_gauge,
)
from watchtower.observability.tracing import (
    configure_tracing,
    create_run_traceparent,
    step_span,
)


@pytest.mark.usefixtures("configured_env")
async def test_metrics_are_aggregated_across_redis_without_tenant_labels(service_urls):
    redis_url = service_urls["redis_url"]
    marker = uuid4().hex
    status = f"success-{marker}"
    provider = f"fake-{marker}"
    await increment(
        redis_url,
        "watchtower_runs_total",
        {"status": status, "tenant_id": "must-not-export"},
    )
    await increment(
        redis_url,
        "watchtower_step_duration_seconds",
        {"type": "model", "provider": provider, "model": "fake"},
        0.2,
    )
    await increment(
        redis_url,
        "watchtower_step_retries_total",
        {"provider": provider, "error_class": "timeout"},
    )
    await increment(
        redis_url,
        "watchtower_fallback_total",
        {"from_model": "first", "to_model": "second"},
    )
    await increment(redis_url, "watchtower_dead_letter_runs_total")
    await increment(
        redis_url,
        "watchtower_cost_micros_total",
        {"provider": provider, "model": "fake", "key_source": "tenant"},
        321,
    )
    await increment(redis_url, "watchtower_stuck_runs_recovered_total")
    await set_gauge(
        redis_url,
        "watchtower_breaker_state",
        1,
        {"scope": "platform", "provider": provider, "credential_id": "must-not-export"},
    )
    await set_gauge(redis_url, "watchtower_outbox_lag_seconds", 2.5)

    rendered = generate_latest(create_registry(redis_url)).decode()

    assert f'watchtower_runs_total{{status="{status}"}} 1.0' in rendered
    assert "tenant_id" not in rendered
    assert "credential_id" not in rendered
    histogram_sample = (
        f'watchtower_step_duration_seconds_count{{model="fake",provider="{provider}",'
        'type="model"} 1.0'
    )
    assert histogram_sample in rendered
    assert f'watchtower_breaker_state{{provider="{provider}",scope="platform"}} 1.0' in rendered
    for name in (
        "watchtower_step_retries_total",
        "watchtower_fallback_total",
        "watchtower_dead_letter_runs_total",
        "watchtower_cost_micros_total",
        "watchtower_stuck_runs_recovered_total",
        "watchtower_outbox_lag_seconds",
    ):
        assert name in rendered


def test_step_spans_continue_trace_and_structured_logs_exclude_payloads():
    configure_tracing(None)
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    parent = create_run_traceparent(
        "run-safe-id",
        "tenant-safe-id",
        {"traceparent": "00-11111111111111111111111111111111-2222222222222222-01"},
    )
    assert parent is not None
    parent_span_id = int(parent.split("-")[2], 16)
    with step_span(
        parent,
        action="model",
        run_id="run-safe-id",
        tenant_id="tenant-safe-id",
        step_index=3,
        provider="fake",
        model="test-model",
    ):
        pass
    with pytest.raises(ValueError, match="prompt body"):
        with step_span(
            parent,
            action="model",
            run_id="run-safe-id",
            tenant_id="tenant-safe-id",
            step_index=5,
            provider="fake",
            model="test-model",
        ):
            raise ValueError("prompt body completion body tool payload whsec_secret")
    with step_span(
        parent,
        action="tool",
        run_id="run-safe-id",
        tenant_id="tenant-safe-id",
        step_index=4,
        provider=None,
        model=None,
    ):
        pass

    spans = [
        span
        for span in exporter.get_finished_spans()
        if span.attributes.get("watchtower.run_id") == "run-safe-id"
    ]
    run_span = next(span for span in spans if span.name == "run")
    model_span = next(span for span in spans if span.name == "step.model")
    tool_span = next(span for span in spans if span.name == "step.tool")
    assert model_span.parent is not None and model_span.parent.span_id == parent_span_id
    assert tool_span.parent is not None and tool_span.parent.span_id == parent_span_id
    assert (
        len({run_span.context.trace_id, model_span.context.trace_id, tool_span.context.trace_id})
        == 1
    )
    assert any(
        span.attributes.get("watchtower.error_class") == "ValueError"
        and span.status.status_code.name == "ERROR"
        for span in spans
    )
    exported_trace = repr([(span.attributes, span.events) for span in spans]).lower()
    assert all(
        secret not in exported_trace
        for secret in ("prompt body", "completion body", "tool payload", "whsec_")
    )

    record = logging.LogRecord(
        "watchtower.events",
        logging.INFO,
        __file__,
        1,
        "step_completed",
        (),
        None,
    )
    record.run_id = "run-safe-id"
    record.tenant_id = "tenant-safe-id"
    record.trace_id = "trace-safe-id"
    record.prompt = "private prompt body"
    record.completion = "private completion body"
    record.tool_payload = "private tool payload"
    record.secret = "whsec_private"
    rendered_log = JsonFormatter().format(record)
    parsed_log = json.loads(rendered_log)
    assert parsed_log["run_id"] == "run-safe-id"
    assert parsed_log["tenant_id"] == "tenant-safe-id"
    assert parsed_log["trace_id"] == "trace-safe-id"
    assert all(
        value not in rendered_log
        for value in ("private prompt", "private completion", "private tool", "whsec_")
    )


def test_grafana_dashboard_is_provisioned_with_required_operational_metrics():
    root = Path(__file__).resolve().parents[1]
    dashboard = json.loads((root / "grafana/dashboards/watchtower.json").read_text())
    provisioning = (root / "grafana/provisioning/dashboards/watchtower.yml").read_text()
    datasource = (root / "grafana/provisioning/datasources/prometheus.yml").read_text()
    expressions = " ".join(
        target["expr"] for panel in dashboard["panels"] for target in panel["targets"]
    )

    for metric in (
        "watchtower_runs_total",
        "watchtower_step_duration_seconds",
        "watchtower_step_retries_total",
        "watchtower_fallback_total",
        "watchtower_cost_micros_total",
        "watchtower_dead_letter_runs_total",
        "watchtower_stuck_runs_recovered_total",
        "watchtower_outbox_lag_seconds",
        "watchtower_breaker_state",
    ):
        assert metric in expressions
    assert "path: /var/lib/grafana/dashboards" in provisioning
    assert "url: http://prometheus:9090" in datasource
    assert "tenant_id" not in expressions
    assert "credential_id" not in expressions
