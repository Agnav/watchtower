from uuid import uuid4

import pytest
from prometheus_client import generate_latest

from watchtower.observability.metrics import (
    create_registry,
    increment,
    set_gauge,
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
    await set_gauge(
        redis_url,
        "watchtower_breaker_state",
        1,
        {"scope": "platform", "provider": provider},
    )

    rendered = generate_latest(create_registry(redis_url)).decode()

    assert f'watchtower_runs_total{{status="{status}"}} 1.0' in rendered
    assert "tenant_id" not in rendered
    histogram_sample = (
        f'watchtower_step_duration_seconds_count{{model="fake",provider="{provider}",'
        'type="model"} 1.0'
    )
    assert (
        histogram_sample in rendered
    )
    assert f'watchtower_breaker_state{{provider="{provider}",scope="platform"}} 1.0' in rendered
