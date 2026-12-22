from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import os
import random
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from watchtower.api.auth import KEY_PREFIX_LENGTH
from watchtower.core.secrets import encrypt_secret
from watchtower.db.models import (
    ApiKey,
    LedgerEntry,
    ModelAttempt,
    ModelPrice,
    Project,
    ProviderCredential,
    Run,
    Step,
    Tenant,
    Tool,
)

ROOT = Path(__file__).resolve().parents[2]
TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["subject", "description"],
    "additionalProperties": False,
}


def compose(project: str, *arguments: str, env: dict[str, str]) -> str:
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            project,
            "--file",
            "docker-compose.yml",
            *arguments,
        ],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"docker compose command failed ({result.returncode}): "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result.stdout.strip()


def compose_env(seed: int, base_port: int) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "WATCHTOWER_MASTER_KEY": base64.b64encode(b"c" * 32).decode(),
            "WATCHTOWER_LOCAL_DEMO": "true",
            "WATCHTOWER_SUBMISSION_RATE_LIMIT": "100000",
            "WATCHTOWER_FAKE_FAILURE_PROBABILITY": "0.05",
            "WATCHTOWER_FAKE_LATENCY_S": "0.02",
            "WATCHTOWER_FAKE_SEED": str(seed),
            "WATCHTOWER_FAKE_TOOL_CALLS_ENABLED": "true",
            "WATCHTOWER_WORKER_LEASE_S": "5",
            "WATCHTOWER_SWEEPER_INTERVAL_S": "1",
            "WATCHTOWER_API_PORT": str(base_port),
            "WATCHTOWER_POSTGRES_PORT": str(base_port + 1),
            "WATCHTOWER_MOCK_TOOLS_PORT": str(base_port + 2),
            "WATCHTOWER_JAEGER_PORT": str(base_port + 3),
            "WATCHTOWER_GRAFANA_PORT": str(base_port + 4),
        }
    )
    return env


async def create_workload(
    base_url: str,
    database_url: str,
    run_count: int,
    seed: int,
    master_key: str,
) -> tuple[list[UUID], UUID, str]:
    tenant_id = uuid4()
    project_id = uuid4()
    api_key = f"ag_live_{secrets.token_urlsafe(32)}"
    tool_auth = {"Authorization": f"Bearer {api_key}"}
    prefix = api_key[:KEY_PREFIX_LENGTH]

    engine = create_async_engine(database_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        tenant = Tenant(
            id=tenant_id,
            name=f"chaos-{seed}",
            workos_org_id=f"org_{uuid4().hex}",
            created_by_user_id="chaos-harness",
        )
        session.add(tenant)
        await session.flush()
        session.add(
            Project(
                id=project_id,
                tenant_id=tenant_id,
                name="Default",
                max_concurrent_runs=run_count,
                submission_rate_limit=run_count,
            )
        )
        await session.flush()
        session.add_all(
            [
                ApiKey(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    name="chaos harness",
                    key_prefix=prefix,
                    key_hash=hashlib.sha256(api_key.encode()).hexdigest(),
                ),
                ProviderCredential(
                    tenant_id=tenant_id,
                    provider="fake",
                    encrypted_secret=encrypt_secret("chaos-fake-provider-key", master_key),
                    key_last4="-key",
                ),
                Tool(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    name="create_ticket",
                    description="Create an idempotent chaos-test ticket",
                    url="http://mock-tools:8081/tools/create_ticket",
                    input_schema=TOOL_SCHEMA,
                    auth_type="none",
                ),
            ]
        )
        fake_price = await session.get(ModelPrice, UUID(int=0))
        if fake_price is None:
            session.add(
                ModelPrice(
                    id=UUID(int=0),
                    provider="fake",
                    model="fake",
                    tier="test",
                    priority=0,
                    input_micros_per_1k=100,
                    output_micros_per_1k=200,
                )
            )
        else:
            fake_price.enabled = True
        await session.commit()
    await engine.dispose()

    semaphore = asyncio.Semaphore(32)

    async def submit(index: int) -> UUID:
        payload: dict[str, object] = (
            {"input": f"chaos-tool:{seed}:{index}", "tools": ["create_ticket"]}
            if index % 2
            else {"input": f"chaos-plain:{seed}:{index}"}
        )
        async with semaphore:
            async with httpx.AsyncClient(base_url=base_url, timeout=20) as client:
                response = await client.post(
                    f"/v1/projects/{project_id}/runs",
                    headers={
                        **tool_auth,
                        "Idempotency-Key": f"m6-chaos-{seed}-{index}",
                    },
                    json=payload,
                )
                response.raise_for_status()
                return UUID(response.json()["run_id"])

    run_ids = await asyncio.gather(*(submit(index) for index in range(run_count)))
    return run_ids, tenant_id, tool_auth["Authorization"]


async def disrupt_workers(project: str, env: dict[str, str], seed: int) -> None:
    randomizer = random.Random(seed)
    killed_workers = 0
    await asyncio.sleep(0.5)
    for iteration in range(4):
        containers: list[str] = []
        restart_deadline = time.monotonic() + 30
        while time.monotonic() < restart_deadline:
            containers = compose(project, "ps", "--quiet", "worker", env=env).splitlines()
            if len(containers) == 4:
                break
            await asyncio.sleep(0.25)
        if containers:
            container_id = randomizer.choice(containers)
            subprocess.run(
                ["docker", "kill", "--signal=KILL", container_id],
                cwd=ROOT,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            killed_workers += 1
        else:
            raise AssertionError("four workers did not restart after SIGKILL")
        if iteration == 1:
            compose(
                project,
                "exec",
                "--no-TTY",
                "redis",
                "redis-cli",
                "FLUSHDB",
                env=env,
            )
        await asyncio.sleep(randomizer.uniform(0.5, 1.5))
    assert killed_workers == 4


async def wait_for_terminal_runs(
    database_url: str,
    run_ids: list[UUID],
    timeout_s: float,
) -> list[Run]:
    engine = create_async_engine(database_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline:
            async with session_factory() as session:
                runs = list((await session.scalars(select(Run).where(Run.id.in_(run_ids)))).all())
            if len(runs) == len(run_ids) and all(
                run.status in {"succeeded", "failed", "cancelled"} for run in runs
            ):
                return runs
            await asyncio.sleep(1)
        terminal_statuses = {"succeeded", "failed", "cancelled"}
        unfinished = [str(run.id) for run in runs if run.status not in terminal_statuses]
        raise AssertionError(f"{len(unfinished)} runs did not reach terminal state")
    finally:
        await engine.dispose()


async def assert_invariants(
    database_url: str,
    tenant_id: UUID,
    run_ids: list[UUID],
    mock_tools_url: str,
    timeout_s: float,
) -> dict[str, int]:
    runs = await wait_for_terminal_runs(database_url, run_ids, timeout_s)
    engine = create_async_engine(database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            steps = list(
                (await session.scalars(select(Step).where(Step.run_id.in_(run_ids)))).all()
            )
            entries = list(
                (
                    await session.scalars(
                        select(LedgerEntry).where(LedgerEntry.tenant_id == tenant_id)
                    )
                ).all()
            )
            tenant = await session.get(Tenant, tenant_id)
            assert tenant is not None

            settled_per_step = dict(
                (
                    await session.execute(
                        select(LedgerEntry.step_id, func.count(LedgerEntry.id))
                        .where(
                            LedgerEntry.tenant_id == tenant_id,
                            LedgerEntry.kind == "settle",
                        )
                        .group_by(LedgerEntry.step_id)
                    )
                ).all()
            )
            attempts_by_step = dict(
                (
                    await session.execute(
                        select(ModelAttempt.step_id, func.count(ModelAttempt.id))
                        .where(ModelAttempt.run_id.in_(run_ids))
                        .group_by(ModelAttempt.step_id)
                    )
                ).all()
            )
            tool_keys = {
                f"{step.run_id}:{step.step_index}" for step in steps if step.type == "tool"
            }
            completed_model_step_ids = {
                step.id for step in steps if step.type == "model" and step.status == "completed"
            }
            expected_run_ids = set(run_ids)
            assert len({run.id for run in runs}) == len(expected_run_ids)
            assert all(run.status in {"succeeded", "failed", "cancelled"} for run in runs)
            steps_by_run: dict[UUID, list[Step]] = {}
            for step in steps:
                steps_by_run.setdefault(step.run_id, []).append(step)
            for run in runs:
                indices = sorted(step.step_index for step in steps_by_run.get(run.id, []))
                assert indices == list(range(len(indices))), (run.id, indices)
            assert all(count == 1 for count in settled_per_step.values())
            assert set(settled_per_step) == completed_model_step_ids
            assert sum(entry.amount_micros for entry in entries) == tenant.balance_micros
            assert tenant.balance_micros >= 0
            assert all(entry.balance_after >= 0 for entry in entries)
            assert all(
                count
                <= sum(
                    step.type == "model" and step.status == "completed" and step.id == step_id
                    for step in steps
                )
                for step_id, count in settled_per_step.items()
            )
            assert all(count >= 1 for count in attempts_by_step.values())
            assert sum(attempts_by_step.values()) >= len(completed_model_step_ids)
    finally:
        await engine.dispose()

    async with httpx.AsyncClient(base_url=mock_tools_url, timeout=10) as client:
        stats_response = await client.get("/__chaos__/ticket-stats")
        stats_response.raise_for_status()
        ticket_request_counts: dict[str, int] = stats_response.json()
    assert set(ticket_request_counts) == tool_keys
    assert all(request_count >= 1 for request_count in ticket_request_counts.values())

    return {
        "runs": len(runs),
        "steps": len(steps),
        "model_attempts": sum(attempts_by_step.values()),
        "settled_steps": len(settled_per_step),
        "unique_tickets": len(ticket_request_counts),
        "ticket_requests": sum(ticket_request_counts.values()),
    }


async def run_repetition(repetition: int, run_count: int, timeout_s: float) -> dict[str, int]:
    project = f"watchtower-m6-chaos-{os.getpid()}-{repetition}"
    base_port = 20000 + (os.getpid() + repetition * 3) % 20000
    env = compose_env(seed=8100 + repetition, base_port=base_port)
    database_url = (
        f"postgresql+asyncpg://watchtower:watchtower@127.0.0.1:{base_port + 1}/watchtower"
    )
    try:
        compose(
            project,
            "up",
            "--detach",
            "--build",
            "--wait",
            "--scale",
            "worker=4",
            env=env,
        )
        run_ids, tenant_id, _ = await create_workload(
            f"http://127.0.0.1:{base_port}",
            database_url,
            run_count,
            8100 + repetition,
            env["WATCHTOWER_MASTER_KEY"],
        )
        disruption = asyncio.create_task(disrupt_workers(project, env, 8100 + repetition))
        stats = await assert_invariants(
            database_url,
            tenant_id,
            run_ids,
            f"http://127.0.0.1:{base_port + 2}",
            timeout_s,
        )
        await disruption
        return stats
    finally:
        compose(project, "down", "--volumes", "--remove-orphans", env=env)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Run the M6 process-level chaos test.")
    parser.add_argument("--runs", type=int, default=1000)
    parser.add_argument("--repetitions", type=int, default=10)
    parser.add_argument("--timeout-seconds", type=float, default=240)
    args = parser.parse_args()
    if args.runs <= 0 or args.repetitions <= 0:
        parser.error("--runs and --repetitions must be positive")

    for repetition in range(args.repetitions):
        stats = await run_repetition(repetition + 1, args.runs, args.timeout_seconds)
        print(f"chaos repetition {repetition + 1}/{args.repetitions}: {stats}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
