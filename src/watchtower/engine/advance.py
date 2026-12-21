import asyncio
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.db.models import Run, Step
from watchtower.providers.base import CompletionRequest, Provider, ProviderError

Clock = Callable[[], datetime]
ProviderRegistry = Mapping[str, Provider]


def utc_now() -> datetime:
    return datetime.now(UTC)


def normalize_messages(run: Run) -> list[dict[str, object]]:
    return normalize_input(run.input, str(run.config_snapshot.get("submission_mode", "input")))


def normalize_input(input_value: object, submission_mode: str) -> list[dict[str, object]]:
    if submission_mode == "messages":
        if not isinstance(input_value, list):
            raise ValueError("Stored message input must be a list")
        return [dict(message) for message in input_value if isinstance(message, dict)]
    if isinstance(input_value, str):
        content: object = input_value
    else:
        content = json.dumps(input_value, ensure_ascii=False, sort_keys=True)
    return [{"role": "user", "content": content}]


async def _heartbeat(
    run_id: UUID,
    claim_token: str,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    lease_s: float,
    clock: Clock,
) -> None:
    interval = max(lease_s / 3, 0.01)
    while True:
        await asyncio.sleep(interval)
        async with session_factory() as session:
            result = await session.execute(
                update(Run)
                .where(Run.id == run_id, Run.locked_by == claim_token)
                .values(locked_until=clock() + timedelta(seconds=lease_s))
                .returning(Run.id)
            )
            renewed_id = result.scalar_one_or_none()
            await session.commit()
        if renewed_id is None:
            return


async def _persist_failure(
    run_id: UUID,
    step_id: UUID,
    claim_token: str,
    error: ProviderError,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
) -> bool:
    now = clock()
    async with session_factory() as session:
        run = await session.scalar(
            select(Run).where(
                Run.id == run_id,
                Run.locked_by == claim_token,
                Run.locked_until > now,
            )
        )
        if run is None:
            return False
        step = await session.get(Step, step_id)
        if step is None:
            return False
        step.status = "failed"
        step.error = {"class": error.kind, "message": str(error)}
        step.finished_at = now
        run.status = "failed"
        run.error = {"code": error.kind, "message": str(error)}
        run.locked_by = None
        run.locked_until = None
        await session.commit()
        return True


async def _persist_success(
    run_id: UUID,
    step_id: UUID,
    claim_token: str,
    response: dict[str, Any],
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
) -> bool:
    now = clock()
    async with session_factory() as session:
        run = await session.scalar(
            select(Run)
            .where(
                Run.id == run_id,
                Run.locked_by == claim_token,
                Run.locked_until > now,
            )
            .with_for_update()
        )
        if run is None:
            return False
        step = await session.scalar(
            select(Step).where(Step.id == step_id).with_for_update()
        )
        if step is None:
            return False
        step.status = "completed"
        step.response = response
        step.finished_at = now
        run.step_count += 1
        run.result = response["text"]
        run.status = "succeeded"
        run.locked_by = None
        run.locked_until = None
        await session.commit()
        return True


async def _release_claim(
    run_id: UUID,
    claim_token: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(Run)
            .where(Run.id == run_id, Run.locked_by == claim_token)
            .values(status="queued", locked_by=None, locked_until=None)
        )
        await session.commit()


async def advance(
    run_id: UUID,
    session_factory: async_sessionmaker[AsyncSession],
    providers: ProviderRegistry,
    *,
    worker_id: str,
    clock: Clock = utc_now,
    lease_s: float = 60,
) -> bool:
    """Claim and execute one model step. Return whether a step was completed."""
    claim_token = f"{worker_id}:{uuid4()}"
    now = clock()
    async with session_factory() as session:
        claim = (
            update(Run)
            .where(
                Run.id == run_id,
                Run.status.in_(("queued", "running")),
                or_(Run.locked_until.is_(None), Run.locked_until < now),
            )
            .values(
                status="running",
                locked_by=claim_token,
                locked_until=now + timedelta(seconds=lease_s),
            )
            .returning(Run)
        )
        run = (await session.execute(claim)).scalar_one_or_none()
        if run is None:
            return False

        step_index = run.step_count
        await session.commit()
        run_input = run.input
        config_snapshot = dict(run.config_snapshot)

    step_id = uuid4()
    now = clock()
    async with session_factory() as session:
        owned = await session.scalar(
            select(Run.id).where(
                Run.id == run_id,
                Run.locked_by == claim_token,
                Run.locked_until > now,
            )
        )
        if owned is None:
            return False
        step = await session.scalar(
            select(Step).where(Step.run_id == run_id, Step.step_index == step_index)
        )
        if step is not None and step.status == "completed":
            return False
        if step is None:
            step = Step(
                id=step_id,
                run_id=run_id,
                step_index=step_index,
                type="model",
                status="in_flight",
                attempt=1,
                started_at=now,
            )
            session.add(step)
        else:
            step_id = step.id
            step.status = "in_flight"
            step.attempt += 1
            step.started_at = now

        provider_name = str(config_snapshot.get("provider", "fake"))
        model_policy = config_snapshot.get("model_policy", {})
        if not isinstance(model_policy, dict):
            model_policy = {}
        model_name = str(model_policy.get("model", "fake"))
        step.provider = provider_name
        step.model = model_name
        messages = normalize_input(
            run_input,
            str(config_snapshot.get("submission_mode", "input")),
        )
        request_body = {"messages": messages}
        step.request = request_body
        await session.commit()

    provider = providers[provider_name]
    heartbeat = asyncio.create_task(
        _heartbeat(
            run_id,
            claim_token,
            session_factory,
            lease_s=lease_s,
            clock=clock,
        )
    )
    try:
        completion = await provider.complete(
            CompletionRequest(model=model_name, messages=messages)
        )
    except ProviderError as error:
        await _persist_failure(
            run_id,
            step_id,
            claim_token,
            error,
            session_factory,
            clock=clock,
        )
        return False
    except asyncio.CancelledError:
        await _release_claim(run_id, claim_token, session_factory)
        raise
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass

    response_data = {
        "text": completion.text,
        "tool_calls": [
            {
                "id": call.id,
                "name": call.name,
                "arguments": call.arguments,
            }
            for call in completion.tool_calls
        ],
        "input_tokens": completion.input_tokens,
        "output_tokens": completion.output_tokens,
        "finish_reason": completion.finish_reason,
    }
    return await _persist_success(
        run_id,
        step_id,
        claim_token,
        response_data,
        session_factory,
        clock=clock,
    )
