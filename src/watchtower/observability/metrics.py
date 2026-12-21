import json
from typing import Any, cast

from prometheus_client import (
    CollectorRegistry,
    generate_latest,
)
from prometheus_client.core import (
    CounterMetricFamily,
    GaugeMetricFamily,
    HistogramMetricFamily,
)
from redis import Redis as SyncRedis
from redis.asyncio import Redis
from redis.exceptions import RedisError

HISTOGRAM_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)
METRIC_LABELS = {
    "watchtower_runs_total": ("status",),
    "watchtower_step_duration_seconds": ("type", "provider", "model"),
    "watchtower_step_retries_total": ("provider", "error_class"),
    "watchtower_fallback_total": ("from_model", "to_model"),
    "watchtower_dead_letter_runs_total": (),
    "watchtower_cost_micros_total": ("provider", "model", "key_source"),
    "watchtower_breaker_state": ("scope", "provider"),
    "watchtower_stuck_runs_recovered_total": (),
    "watchtower_outbox_lag_seconds": (),
}
HISTOGRAM_NAMES = {"watchtower_step_duration_seconds"}
GAUGE_NAMES = {"watchtower_breaker_state", "watchtower_outbox_lag_seconds"}
PREFIX = "watchtower:metrics:"


def metric_key(name: str, labels: dict[str, str]) -> str:
    return f"{PREFIX}{name}:{json.dumps(labels, sort_keys=True, separators=(',', ':'))}"


async def increment(
    redis_url: str,
    name: str,
    labels: dict[str, str] | None = None,
    value: float = 1,
) -> None:
    allowed = set(METRIC_LABELS[name])
    safe_labels = {key: str(value) for key, value in (labels or {}).items() if key in allowed}
    key = metric_key(name, safe_labels)
    try:
        async with Redis.from_url(redis_url, decode_responses=True) as redis:
            if name in HISTOGRAM_NAMES:
                pipeline = redis.pipeline()
                pipeline.hincrbyfloat(key, "count", 1)
                pipeline.hincrbyfloat(key, "sum", value)
                for bucket in HISTOGRAM_BUCKETS:
                    if value <= bucket:
                        pipeline.hincrby(key, f"bucket:{bucket:g}", 1)
                pipeline.hincrby(key, "bucket:+Inf", 1)
                await pipeline.execute()
            else:
                await cast(Any, redis.hincrbyfloat(key, "value", value))
    except RedisError:
        return


async def set_gauge(
    redis_url: str,
    name: str,
    value: float,
    labels: dict[str, str] | None = None,
) -> None:
    try:
        async with Redis.from_url(redis_url, decode_responses=True) as redis:
            await cast(
                Any,
                redis.hset(metric_key(name, labels or {}), mapping={"value": value}),
            )
    except RedisError:
        return


async def update_breaker_gauges(redis_url: str, states: dict[tuple[str, str], float]) -> None:
    for (scope, provider), value in states.items():
        await set_gauge(
            redis_url,
            "watchtower_breaker_state",
            value,
            {"scope": scope, "provider": provider},
        )


class RedisMetricsCollector:
    def __init__(self, redis_url: str) -> None:
        self.redis = SyncRedis.from_url(redis_url, decode_responses=True, socket_timeout=2)

    def collect(self):
        values: dict[str, list[tuple[dict[str, str], dict[str, str]]]] = {
            name: [] for name in METRIC_LABELS
        }
        for key in self.redis.scan_iter(match=f"{PREFIX}*"):
            remainder = key.removeprefix(PREFIX)
            name, raw_labels = remainder.split(":", maxsplit=1)
            if name not in values:
                continue
            try:
                labels = json.loads(raw_labels)
                fields = cast(dict[str, str], self.redis.hgetall(key))
            except (TypeError, ValueError):
                continue
            if isinstance(labels, dict):
                values[name].append((labels, fields))

        for name, samples in values.items():
            label_names = list(METRIC_LABELS[name])
            if name in HISTOGRAM_NAMES:
                family = HistogramMetricFamily(
                    name,
                    "Watchtower step duration",
                    labels=label_names,
                )
                for labels, fields in samples:
                    buckets = [
                        (
                            f"{bucket:g}",
                            float(fields.get(f"bucket:{bucket:g}", "0")),
                        )
                        for bucket in HISTOGRAM_BUCKETS
                    ]
                    buckets.append(("+Inf", float(fields.get("bucket:+Inf", "0"))))
                    family.add_metric(
                        [str(labels.get(label, "")) for label in label_names],
                        buckets,
                        float(fields.get("sum", "0")),
                        float(fields.get("count", "0")),
                    )
            elif name in GAUGE_NAMES:
                family = GaugeMetricFamily(
                    name,
                    "Watchtower current operational gauge",
                    labels=label_names,
                )
                for labels, fields in samples:
                    family.add_metric(
                        [str(labels.get(label, "")) for label in label_names],
                        float(fields.get("value", "0")),
                    )
            else:
                family_name = name.removesuffix("_total")
                family = CounterMetricFamily(
                    family_name,
                    "Watchtower operational total",
                    labels=label_names,
                )
                for labels, fields in samples:
                    family.add_metric(
                        [str(labels.get(label, "")) for label in label_names],
                        float(fields.get("value", "0")),
                    )
            yield family


def create_registry(redis_url: str) -> CollectorRegistry:
    registry = CollectorRegistry()
    registry.register(RedisMetricsCollector(redis_url))
    return registry


def render_metrics(registry: CollectorRegistry) -> bytes:
    return generate_latest(registry)
