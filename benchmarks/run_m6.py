from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from watchtower.db.models import ModelAttempt, Project, Run, Step
from watchtower.engine.billing import Price, calculate_cost

BASE_URL = os.getenv("WATCHTOWER_BASE_URL", "http://127.0.0.1:8000")
PROJECT_ID = os.getenv("WATCHTOWER_PROJECT_ID")
API_KEY = os.getenv("WATCHTOWER_API_KEY")
DATABASE_URL = os.getenv(
    "WATCHTOWER_DATABASE_URL",
    "postgresql+asyncpg://watchtower:watchtower@127.0.0.1:15432/watchtower",
)


def percentile(values: list[float], quantile: float) -> float:
    if not values:
        raise ValueError("cannot calculate a percentile without measurements")
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int((len(ordered) - 1) * quantile + 0.999999)))
    return ordered[index]


async def run_benchmark(run_count: int) -> dict[str, object]:
    if not PROJECT_ID or not API_KEY:
        raise ValueError("Set WATCHTOWER_PROJECT_ID and WATCHTOWER_API_KEY for the benchmark")
    project_id = UUID(PROJECT_ID)
    auth = {"Authorization": f"Bearer {API_KEY}"}

    engine = create_async_engine(DATABASE_URL)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        project = await session.get(Project, project_id)
        if project is None or project.deleted_at is not None:
            raise ValueError("WATCHTOWER_PROJECT_ID must identify an active project")
        project.max_concurrent_runs = run_count
        project.submission_rate_limit = run_count
        await session.commit()
    await engine.dispose()

    client = httpx.AsyncClient(
        base_url=BASE_URL, timeout=30, limits=httpx.Limits(max_connections=200)
    )
    latencies: list[float] = []
    accepted_ids: list[UUID] = []
    semaphore = asyncio.Semaphore(100)
    start = time.perf_counter()

    async def submit(index: int) -> None:
        async with semaphore:
            submitted_at = time.perf_counter()
            response = await client.post(
                f"/v1/projects/{project_id}/runs",
                headers={**auth, "Idempotency-Key": f"m6-bench-{project_id}-{index}"},
                json={"input": f"benchmark request {index}"},
            )
            response.raise_for_status()
            latencies.append((time.perf_counter() - submitted_at) * 1000)
            accepted_ids.append(UUID(response.json()["run_id"]))

    try:
        await asyncio.gather(*(submit(index) for index in range(run_count)))
    finally:
        await client.aclose()
    submission_elapsed_s = time.perf_counter() - start

    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            runs = list((await session.scalars(select(Run).where(Run.id.in_(accepted_ids)))).all())
        await engine.dispose()
        if len(runs) == run_count and all(
            run.status in {"succeeded", "failed", "cancelled"} for run in runs
        ):
            break
        await asyncio.sleep(0.5)
    else:
        raise TimeoutError("benchmark runs did not reach terminal states within 300 seconds")
    if any(run.status != "succeeded" for run in runs):
        raise AssertionError("the no-failure Fake workload must succeed before timing is valid")

    engine = create_async_engine(DATABASE_URL)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        steps = list(
            (await session.scalars(select(Step).where(Step.run_id.in_(accepted_ids)))).all()
        )
        attempts = list(
            (
                await session.scalars(
                    select(ModelAttempt).where(ModelAttempt.run_id.in_(accepted_ids))
                )
            ).all()
        )
    await engine.dispose()

    attempts_by_step: dict[UUID, float] = {}
    for attempt in attempts:
        if attempt.finished_at is not None:
            attempts_by_step[attempt.step_id] = attempts_by_step.get(attempt.step_id, 0) + max(
                0, (attempt.finished_at - attempt.started_at).total_seconds() * 1000
            )
    step_overheads = [
        max(
            0,
            (step.finished_at - step.started_at).total_seconds() * 1000
            - attempts_by_step.get(step.id, 0),
        )
        for step in steps
        if step.type == "model" and step.started_at is not None and step.finished_at is not None
    ]

    price_rates = {
        "cheap": Price("fake", "fake-cheap", 100, 200),
        "balanced": Price("fake", "fake-balanced", 250, 500),
        "premium": Price("fake", "fake-premium", 800, 1600),
    }
    route_costs = {
        name: calculate_cost(
            input_tokens=800,
            output_tokens=150,
            price=price,
            key_source="tenant",
            markup_bps=0,
            platform_fee_micros=0,
        ).billed_micros
        for name, price in price_rates.items()
    }
    auto_large_cost = calculate_cost(
        input_tokens=3_000,
        output_tokens=150,
        price=price_rates["balanced"],
        key_source="tenant",
        markup_bps=0,
        platform_fee_micros=0,
    ).billed_micros

    return {
        "runs_requested": run_count,
        "runs_terminal": len(runs),
        "submission_p95_ms": round(percentile(latencies, 0.95), 3),
        "gateway_step_overhead_p95_ms": round(percentile(step_overheads, 0.95), 3),
        "sustained_submissions_per_second": round(run_count / submission_elapsed_s, 3),
        "submission_elapsed_seconds": round(submission_elapsed_s, 3),
        "sampled_model_steps": len(step_overheads),
        "routing_cost_comparison": {
            "method": (
                "Fake price table; 800 input and 150 output tokens; BYOK provider cost only."
            ),
            "rates_micros_per_1k": {
                name: {
                    "input": price.input_micros_per_1k,
                    "output": price.output_micros_per_1k,
                }
                for name, price in price_rates.items()
            },
            "quality_claim": "none; cost-only comparison",
            "costs_micros": {
                "fixed_cheap": route_costs["cheap"],
                "fixed_balanced": route_costs["balanced"],
                "fixed_premium": route_costs["premium"],
                "tier_cheap_small_input": route_costs["cheap"],
                "auto_large_input_balanced": auto_large_cost,
            },
        },
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description="Measure M6 local submission and step overhead.")
    parser.add_argument("--runs", type=int, default=250)
    args = parser.parse_args()
    if args.runs <= 0:
        parser.error("--runs must be positive")
    print(json.dumps(await run_benchmark(args.runs), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
