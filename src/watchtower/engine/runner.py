import asyncio
import random
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.config import Settings
from watchtower.core.secrets import SecretConfigurationError, decrypt_secret
from watchtower.db.models import (
    ModelAttempt,
    ModelPrice,
    Outbox,
    Project,
    ProviderCredential,
    Run,
    Step,
    Tool,
)
from watchtower.engine.billing import Price, calculate_cost, reserve_attempt, settle_attempt
from watchtower.observability.logging import log_event
from watchtower.observability.metrics import increment, update_breaker_gauges
from watchtower.observability.tracing import step_span
from watchtower.providers.base import CompletionRequest, Provider, ProviderError
from watchtower.providers.circuit_breaker import provider_circuit_breakers
from watchtower.tools.executor import ToolExecutionConfig, ToolExecutionResult, execute_tool
from watchtower.webhooks import record_terminal_delivery

Clock = Callable[[], datetime]
ProviderRegistry = Mapping[str, Provider]
ToolExecutor = Callable[..., Awaitable[ToolExecutionResult]]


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
            renewed = result.scalar_one_or_none()
            await session.commit()
        if renewed is None:
            return


async def _release_claim(
    run_id: UUID,
    claim_token: str,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings,
) -> None:
    async with session_factory() as session:
        run = await session.scalar(
            select(Run).where(Run.id == run_id, Run.locked_by == claim_token).with_for_update()
        )
        if run is not None:
            run.status = "cancelled" if run.cancel_requested else "queued"
            run.locked_by = None
            run.locked_until = None
            if run.status == "cancelled":
                await record_terminal_delivery(
                    session,
                    run,
                    now=datetime.now(UTC),
                    redis_url=settings.redis_url,
                )
        await session.commit()


def _tool_calls(response: dict[str, Any]) -> list[dict[str, Any]]:
    calls = response.get("tool_calls", [])
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def _messages_from_steps(
    input_value: object,
    submission_mode: str,
    completed_steps: list[Step],
    system_prompt: str | None = None,
) -> list[dict[str, object]]:
    from watchtower.engine.advance import normalize_input

    messages = normalize_input(input_value, submission_mode)
    if system_prompt:
        messages.insert(0, {"role": "system", "content": system_prompt})
    for step in completed_steps:
        response = step.response or {}
        if step.type == "model":
            message: dict[str, object] = {"role": "assistant", "content": response.get("text")}
            calls = _tool_calls(response)
            if calls:
                message["tool_calls"] = calls
            messages.append(message)
        elif step.type == "tool":
            request = step.request or {}
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": request.get("tool_call_id", ""),
                    "content": response.get("content", ""),
                }
            )
    return messages


async def _persist_step(
    run_id: UUID,
    step_id: UUID,
    claim_token: str,
    response: dict[str, Any],
    attempt_id: UUID | None,
    *,
    final: bool,
    attempt_finished_at: datetime | None = None,
    session_factory: async_sessionmaker[AsyncSession],
    clock: Clock,
    settings: Settings,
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
        step = await session.scalar(select(Step).where(Step.id == step_id).with_for_update())
        if step is None or step.status != "in_flight":
            return False

        step.status = "completed"
        step.response = response
        step.finished_at = now
        duration_s = (now - step.started_at).total_seconds() if step.started_at is not None else 0.0
        await increment(
            settings.redis_url,
            "watchtower_step_duration_seconds",
            {
                "type": step.type,
                "provider": step.provider or "tool",
                "model": step.model or "",
            },
            duration_s,
        )
        if attempt_id is not None:
            attempt = await session.scalar(
                select(ModelAttempt).where(ModelAttempt.id == attempt_id).with_for_update()
            )
            if attempt is not None:
                await settle_attempt(
                    session,
                    attempt=attempt,
                    input_tokens=int(response.get("input_tokens", 0)),
                    output_tokens=int(response.get("output_tokens", 0)),
                    usage_known=True,
                    successful=True,
                    finished_at=attempt_finished_at or now,
                )
                if attempt.provider_cost_micros is not None:
                    await increment(
                        settings.redis_url,
                        "watchtower_cost_micros_total",
                        {
                            "provider": attempt.provider,
                            "model": attempt.model,
                            "key_source": attempt.key_source,
                        },
                        attempt.provider_cost_micros,
                    )
                if attempt.bound_exceeded:
                    run.status = "failed"
                    failure_details: dict[str, object] = {
                        "code": "usage_exceeded_budget_bound",
                        "message": "Provider-reported usage exceeded the reserved model cost bound",
                    }
                    run.error = failure_details
                    step.status = "failed"
                    step.error = failure_details
                    step.finished_at = now
                    run.locked_by = None
                    run.locked_until = None
                    await record_terminal_delivery(
                        session, run, now=now, redis_url=settings.redis_url
                    )
                    await session.commit()
                    return False
        run.step_count += 1
        run.locked_by = None
        run.locked_until = None
        if run.cancel_requested:
            run.status = "cancelled"
        elif final:
            run.status = "succeeded"
            run.result = response.get("text")
        else:
            run.status = "queued"
            session.add(
                Outbox(
                    topic="advance",
                    payload={"run_id": str(run_id)},
                    available_at=now,
                )
            )
        if run.status in {"succeeded", "failed", "cancelled"}:
            await record_terminal_delivery(session, run, now=now, redis_url=settings.redis_url)
        await session.commit()
        log_event(
            "step_completed",
            run_id=str(run.id),
            tenant_id=str(run.tenant_id),
            trace_id=run.traceparent.split("-")[1] if run.traceparent else None,
            step_index=step.step_index,
            provider=step.provider or "tool",
            model=step.model or "",
            duration_s=duration_s,
            status=step.status,
        )
        return True


async def _persist_provider_failure(
    run_id: UUID,
    step_id: UUID,
    claim_token: str,
    error: ProviderError,
    attempt_id: UUID | None,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    settings: Settings,
) -> None:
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
            return
        step = await session.scalar(select(Step).where(Step.id == step_id).with_for_update())
        if step is None:
            return
        step.status = "failed"
        step.error = {"class": error.kind, "message": str(error)}
        step.finished_at = now
        transient = error.kind in {"transient", "rate_limited"}
        retry_limit = settings.max_model_attempts * (run.replay_count + 1)
        can_retry = transient and step.attempt < retry_limit
        if run.cancel_requested:
            run.status = "cancelled"
        elif can_retry:
            await increment(
                settings.redis_url,
                "watchtower_step_retries_total",
                {"provider": step.provider or "unknown", "error_class": error.kind},
            )
            ceiling = min(
                settings.retry_cap_s,
                settings.retry_base_s * (2 ** max(0, step.attempt - 1)),
            )
            delay = random.uniform(0, ceiling)
            if error.retry_after is not None:
                delay = max(delay, min(error.retry_after, settings.retry_cap_s))
            retry_at = now + timedelta(seconds=delay)
            step.status = "retry_wait"
            run.status = "queued"
            run.next_attempt_at = retry_at
            session.add(
                Outbox(
                    topic="advance",
                    payload={"run_id": str(run_id)},
                    available_at=retry_at,
                )
            )
        else:
            run.status = "failed"
            if transient:
                run.dead_lettered = True
            error_code = error.kind
            if error.kind == "auth":
                error_code = (
                    "credential_invalid"
                    if run.config_snapshot.get("key_source") == "tenant"
                    else "provider_auth_failed"
                )
            run.error = {"code": error_code, "message": str(error)}
        if run.status in {"failed", "cancelled"}:
            await record_terminal_delivery(session, run, now=now, redis_url=settings.redis_url)
        run.locked_by = None
        run.locked_until = None
        if attempt_id is not None:
            attempt = await session.scalar(
                select(ModelAttempt).where(ModelAttempt.id == attempt_id).with_for_update()
            )
            if attempt is not None:
                attempt.error_class = error.kind
                await settle_attempt(
                    session,
                    attempt=attempt,
                    input_tokens=0,
                    output_tokens=0,
                    usage_known=False,
                    successful=False,
                    finished_at=now,
                )
        await session.commit()
        log_event(
            "model_attempt_failed",
            run_id=str(run.id),
            tenant_id=str(run.tenant_id),
            trace_id=run.traceparent.split("-")[1] if run.traceparent else None,
            step_index=step.step_index,
            provider=step.provider or "unknown",
            model=step.model or "",
            attempt=step.attempt,
            error_class=error.kind,
            status=run.status,
        )


async def _check_dispatch_guards(
    run_id: UUID,
    claim_token: str,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    settings: Settings,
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
        project_is_active = await session.scalar(
            select(Project.id).where(
                Project.id == run.project_id,
                Project.deleted_at.is_(None),
            )
        )
        limits = run.config_snapshot.get("limits", {})
        max_steps = limits.get("max_steps") if isinstance(limits, dict) else None
        if project_is_active is None:
            run.status = "cancelled"
            run.cancel_requested = True
        elif run.cancel_requested:
            run.status = "cancelled"
        elif run.deadline_at <= now:
            run.status = "failed"
            run.error = {
                "code": "deadline_exceeded",
                "message": "Run exceeded its deadline",
            }
        elif isinstance(max_steps, int) and run.step_count >= max_steps:
            run.status = "failed"
            run.error = {
                "code": "max_steps_exceeded",
                "message": "Run exceeded its maximum step count",
            }
        else:
            return True
        await record_terminal_delivery(session, run, now=now, redis_url=settings.redis_url)
        run.locked_by = None
        run.locked_until = None
        await session.commit()
        return False


async def _schedule_tool_retry(
    run_id: UUID,
    step_id: UUID,
    claim_token: str,
    attempt_number: int,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings,
    clock: Clock,
) -> bool:
    if attempt_number >= settings.max_tool_attempts:
        return False
    now = clock()
    ceiling = min(
        settings.retry_cap_s,
        settings.retry_base_s * (2 ** max(0, attempt_number - 1)),
    )
    retry_at = now + timedelta(seconds=random.uniform(0, ceiling))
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
        step = await session.scalar(select(Step).where(Step.id == step_id).with_for_update())
        if run is None or step is None or step.status != "in_flight":
            return False
        step.status = "retry_wait"
        step.finished_at = now
        run.status = "queued"
        run.next_attempt_at = retry_at
        run.locked_by = None
        run.locked_until = None
        session.add(
            Outbox(
                topic="advance",
                payload={"run_id": str(run_id)},
                available_at=retry_at,
            )
        )
        await increment(
            settings.redis_url,
            "watchtower_step_retries_total",
            {"provider": "tool", "error_class": "transient"},
        )
        await session.commit()
    return True


async def _select_model_candidate(
    session: AsyncSession,
    *,
    step: Step,
    tenant_id: UUID,
    policy: dict[str, Any],
    messages: list[dict[str, object]],
    key_source: str,
    providers: ProviderRegistry,
    settings: Settings,
    breaker_tenant_id: str | None,
) -> tuple[str, str, str | None] | None:
    mode = str(policy.get("mode", "fixed"))
    candidates: list[tuple[str, str]] = []
    if mode == "fallback_chain":
        configured = policy.get("models", [])
        if isinstance(configured, list):
            candidates = [
                (str(item.get("provider", "fake")), str(item["model"]))
                for item in configured
                if isinstance(item, dict) and isinstance(item.get("model"), str)
            ]
    elif mode in {"tier", "auto"}:
        tier = str(policy.get("tier", "balanced"))
        if mode == "auto":
            estimated_tokens = sum(
                len(str(message.get("content", "")).encode()) for message in messages
            )
            tool_results = sum(message.get("role") == "tool" for message in messages)
            threshold = int(policy.get("auto_cheap_max_input_tokens", 2_000))
            tier = "cheap" if estimated_tokens <= threshold and tool_results < 2 else "balanced"
        tier_prices = (
            await session.scalars(
                select(ModelPrice)
                .where(ModelPrice.enabled.is_(True), ModelPrice.tier == tier)
                .order_by(ModelPrice.priority, ModelPrice.provider, ModelPrice.model)
            )
        ).all()
        remaining_prices = (
            await session.scalars(
                select(ModelPrice)
                .where(ModelPrice.enabled.is_(True), ModelPrice.tier != tier)
                .order_by(ModelPrice.priority, ModelPrice.provider, ModelPrice.model)
            )
        ).all()
        candidates = [(price.provider, price.model) for price in [*tier_prices, *remaining_prices]]
    else:
        candidates = [
            (
                str(policy.get("provider", "fake")),
                str(policy.get("model", "fake")),
            )
        ]
    candidates = list(dict.fromkeys(candidates))
    candidates = [
        candidate
        for candidate in candidates
        if candidate[0] in providers
        and provider_circuit_breakers.is_available(
            candidate[0],
            tenant_id=breaker_tenant_id,
        )
    ]
    configured_prices = (
        await session.execute(
            select(ModelPrice.provider, ModelPrice.model).where(ModelPrice.enabled.is_(True))
        )
    ).all()
    price_keys = {(provider_name, model_name) for provider_name, model_name in configured_prices}
    candidates = [candidate for candidate in candidates if candidate in price_keys]
    if key_source == "tenant":
        credentials = (
            await session.scalars(
                select(ProviderCredential).where(
                    ProviderCredential.tenant_id == tenant_id,
                    ProviderCredential.revoked_at.is_(None),
                )
            )
        ).all()
        usable_providers = {credential.provider for credential in credentials}
        candidates = [candidate for candidate in candidates if candidate[0] in usable_providers]
    if not candidates:
        return None

    previous = (
        await session.scalars(
            select(ModelAttempt)
            .where(ModelAttempt.step_id == step.id)
            .order_by(ModelAttempt.attempt)
        )
    ).all()
    if not previous:
        provider_name, model_name = candidates[0]
    else:
        last = previous[-1]
        identity = (last.provider, last.model)
        index = candidates.index(identity) if identity in candidates else 0
        same_attempts = sum((item.provider, item.model) == identity for item in previous)
        primary_attempts = policy.get("primary_attempts", 2)
        if type(primary_attempts) is not int:
            primary_attempts = 2
        primary_attempts = min(10, max(1, primary_attempts))
        can_try_same = last.error_class is None or (
            last.error_class in {"transient", "rate_limited"} and same_attempts < primary_attempts
        )
        if can_try_same or index + 1 >= len(candidates):
            provider_name, model_name = identity
        else:
            provider_name, model_name = candidates[index + 1]
        if (provider_name, model_name) != identity:
            await increment(
                settings.redis_url,
                "watchtower_fallback_total",
                {"from_model": last.model, "to_model": model_name},
            )

    if not provider_circuit_breakers.allow(
        provider_name,
        tenant_id=breaker_tenant_id,
    ):
        remaining = [candidate for candidate in candidates if candidate[0] != provider_name]
        if not remaining:
            return None
        provider_name, model_name = remaining[0]
        if not provider_circuit_breakers.allow(
            provider_name,
            tenant_id=breaker_tenant_id,
        ):
            return None

    api_key: str | None = None
    if key_source == "tenant":
        credential = await session.scalar(
            select(ProviderCredential).where(
                ProviderCredential.tenant_id == tenant_id,
                ProviderCredential.provider == provider_name,
                ProviderCredential.revoked_at.is_(None),
            )
        )
        if credential is None:
            return None
        try:
            api_key = decrypt_secret(credential.encrypted_secret, settings.master_key)
        except (ValueError, UnicodeDecodeError, SecretConfigurationError) as error:
            raise ProviderError(
                "auth", "The tenant provider credential cannot be decrypted"
            ) from error
    return provider_name, model_name, api_key


async def advance_one_step(
    run_id: UUID,
    session_factory: async_sessionmaker[AsyncSession],
    providers: ProviderRegistry,
    *,
    worker_id: str,
    clock: Clock,
    lease_s: float,
    settings: Settings | None,
    tool_executor: ToolExecutor | None,
) -> bool:
    active_settings = settings or Settings()
    execute = tool_executor or execute_tool
    claim_token = f"{worker_id}:{uuid4()}"
    now = clock()
    fallback_from_model: str | None = None
    async with session_factory() as session:
        claim = (
            update(Run)
            .where(
                Run.id == run_id,
                Run.status.in_(("queued", "running")),
                or_(Run.locked_until.is_(None), Run.locked_until < now),
                or_(Run.next_attempt_at.is_(None), Run.next_attempt_at <= now),
            )
            .values(
                status="running",
                locked_by=claim_token,
                locked_until=now + timedelta(seconds=lease_s),
                next_attempt_at=None,
            )
            .returning(Run)
        )
        run = (await session.execute(claim)).scalar_one_or_none()
        if run is None:
            return False
        step_index = run.step_count
        tenant_id = run.tenant_id
        project_id = run.project_id
        input_value = run.input
        snapshot = dict(run.config_snapshot)
        traceparent = run.traceparent
        await session.commit()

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
        if not await _check_dispatch_guards(
            run_id,
            claim_token,
            session_factory,
            clock=clock,
            settings=active_settings,
        ):
            return False
        run = await session.scalar(
            select(Run)
            .where(
                Run.id == run_id,
                Run.locked_by == claim_token,
                Run.locked_until > clock(),
            )
            .with_for_update()
        )
        if run is None:
            return False

        completed_steps = list(
            (
                await session.scalars(
                    select(Step)
                    .where(Step.run_id == run_id, Step.status == "completed")
                    .order_by(Step.step_index)
                )
            ).all()
        )
        last_model = next(
            (step for step in reversed(completed_steps) if step.type == "model"),
            None,
        )
        pending_call: dict[str, Any] | None = None
        if last_model is not None:
            calls = _tool_calls(last_model.response or {})
            tools_after_model = [
                step
                for step in completed_steps
                if step.type == "tool" and step.step_index > last_model.step_index
            ]
            if len(tools_after_model) < len(calls):
                pending_call = calls[len(tools_after_model)]

        model_tool_names = snapshot.get("tools", [])
        if not isinstance(model_tool_names, list):
            model_tool_names = []
        allowed_names = [name for name in model_tool_names if isinstance(name, str)]
        snapshot_definitions = snapshot.get("tool_definitions", [])
        if isinstance(snapshot_definitions, list) and snapshot_definitions:
            definitions_by_name = {
                definition["name"]: definition
                for definition in snapshot_definitions
                if isinstance(definition, dict) and isinstance(definition.get("name"), str)
            }
            credential_ids = [
                UUID(str(definition["credential_ref"]))
                for definition in definitions_by_name.values()
                if isinstance(definition.get("credential_ref"), str)
            ]
            credential_rows = (
                (
                    await session.scalars(
                        select(Tool).where(
                            Tool.project_id == project_id,
                            Tool.id.in_(credential_ids),
                        )
                    )
                ).all()
                if credential_ids
                else []
            )
            credentials_by_id = {
                str(tool.id): tool.auth_secret_encrypted for tool in credential_rows
            }
            tools_by_name = {
                name: ToolExecutionConfig(
                    id=UUID(str(definition["id"])),
                    name=name,
                    description=str(definition.get("description", "")),
                    url=str(definition.get("url", "")),
                    input_schema=definition.get("input_schema", {}),
                    auth_type=str(definition.get("auth_type", "none")),
                    auth_secret_encrypted=credentials_by_id.get(
                        str(definition.get("credential_ref"))
                    ),
                    timeout_ms=int(definition.get("timeout_ms", 5000)),
                )
                for name, definition in definitions_by_name.items()
            }
        else:
            registered_tools = list(
                (
                    await session.scalars(
                        select(Tool).where(
                            Tool.project_id == project_id,
                            Tool.name.in_(allowed_names),
                        )
                    )
                ).all()
            )
            tools_by_name = {tool.name: tool for tool in registered_tools}
        registered_tools = list(tools_by_name.values())

        if pending_call is None:
            action = "model"
            messages = _messages_from_steps(
                input_value,
                str(snapshot.get("submission_mode", "input")),
                completed_steps,
                str(snapshot["system_prompt"])
                if isinstance(snapshot.get("system_prompt"), str)
                else None,
            )
            model_tools: list[dict[str, object]] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                }
                for tool in sorted(registered_tools, key=lambda item: item.name)
            ]
            raw_model_policy = snapshot.get("model_policy", {})
            model_policy = (
                cast(dict[str, object], raw_model_policy)
                if isinstance(raw_model_policy, dict)
                else {}
            )
            provider_name = str(model_policy.get("provider", snapshot.get("provider", "fake")))
            model_name = str(model_policy.get("model", "fake"))
            request_body: dict[str, object] = {
                "messages": messages,
                "tools": model_tools,
            }
        else:
            action = "tool"
            messages = []
            model_tools = []
            provider_name = None
            model_name = None
            request_body = {
                "tool_call_id": pending_call.get("id", ""),
                "tool_name": pending_call.get("name", ""),
                "arguments": pending_call.get("arguments", {}),
            }
        tenant_provider_key: str | None = None
        existing = await session.scalar(
            select(Step).where(Step.run_id == run_id, Step.step_index == step_index)
        )
        now = clock()
        if existing is not None and existing.status == "completed":
            return False
        if existing is None:
            step = Step(
                id=uuid4(),
                run_id=run_id,
                step_index=step_index,
                type=action,
                status="in_flight",
                attempt=1,
                started_at=now,
            )
            session.add(step)
        else:
            step = existing
            step.type = action
            step.status = "in_flight"
            step.attempt += 1
            step.started_at = now
        step.provider = provider_name
        step.model = model_name
        step.request = request_body
        step_id = step.id
        attempt_record: ModelAttempt | None = None
        if action == "model":
            policy = snapshot.get("model_policy", {})
            if not isinstance(policy, dict):
                policy = {}
            key_source = str(snapshot.get("key_source", "platform"))
            candidate = await _select_model_candidate(
                session,
                step=step,
                tenant_id=tenant_id,
                policy=policy,
                messages=messages,
                key_source=key_source,
                providers=providers,
                settings=active_settings,
                breaker_tenant_id=str(tenant_id) if key_source == "tenant" else None,
            )
            if candidate is None:
                run.status = "failed"
                failure_details: dict[str, object] = {
                    "code": "no_usable_provider",
                    "message": "No configured model and credential combination is available",
                }
                run.error = failure_details
                step.status = "failed"
                step.error = {
                    "class": "no_usable_provider",
                    "message": str(failure_details["message"]),
                }
                step.finished_at = now
                run.locked_by = None
                run.locked_until = None
                await record_terminal_delivery(
                    session, run, now=now, redis_url=active_settings.redis_url
                )
                await session.commit()
                return False
            provider_name, model_name, tenant_provider_key = candidate
            step.provider = provider_name
            step.model = model_name
            max_output_tokens = int(policy.get("max_output_tokens", 1024))
            attempt_record, reserve_error = await reserve_attempt(
                session,
                run=run,
                step=step,
                provider=provider_name or "fake",
                model=model_name or "fake",
                key_source=key_source,
                messages=messages,
                max_output_tokens=max_output_tokens,
                markup_bps=active_settings.markup_bps,
                platform_fee_micros=active_settings.platform_fee_per_step_micros,
                started_at=now,
            )
            if attempt_record is not None and attempt_record.attempt > 1:
                previous_attempt = await session.scalar(
                    select(ModelAttempt)
                    .where(
                        ModelAttempt.step_id == step.id,
                        ModelAttempt.attempt < attempt_record.attempt,
                    )
                    .order_by(ModelAttempt.attempt.desc())
                    .limit(1)
                )
                if previous_attempt is not None and previous_attempt.model != model_name:
                    fallback_from_model = previous_attempt.model
            if attempt_record is None:
                provider_circuit_breakers.release_probe(
                    provider_name,
                    tenant_id=str(tenant_id) if key_source == "tenant" else None,
                )
                error_code = reserve_error or "budget_exceeded"
                error_message = {
                    "pricing_unavailable": (
                        "No enabled price is configured for this provider and model"
                    ),
                    "input_cost_unbounded": "Input exceeds the supported billing bound",
                    "insufficient_balance": (
                        "Tenant balance does not cover the estimated model charge"
                    ),
                    "budget_exceeded": (
                        "Run or monthly budget does not cover the estimated model cost"
                    ),
                }.get(error_code, "The model attempt could not be reserved")
                run.status = "failed"
                run.error = {
                    "code": error_code,
                    "message": error_message,
                }
                step.status = "failed"
                step.error = {"class": error_code, "message": error_message}
                step.finished_at = now
                run.locked_by = None
                run.locked_until = None
                await record_terminal_delivery(
                    session, run, now=now, redis_url=active_settings.redis_url
                )
                await session.commit()
                return False
        await session.commit()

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
        if action == "model":
            provider = providers[provider_name or "fake"]
            policy = snapshot.get("model_policy", {})
            max_output_tokens = (
                int(policy.get("max_output_tokens", 1024)) if isinstance(policy, dict) else 1024
            )
            completion_request = CompletionRequest(
                model=model_name or "fake",
                messages=messages,
                tools=model_tools,
                max_output_tokens=max_output_tokens,
            )
            with step_span(
                traceparent,
                action="model",
                run_id=str(run_id),
                tenant_id=str(tenant_id),
                step_index=step_index,
                provider=provider_name,
                model=model_name,
            ) as span:
                span.set_attribute("watchtower.attempt", step.attempt)
                span.set_attribute(
                    "watchtower.key_source", str(snapshot.get("key_source", "platform"))
                )
                if attempt_record is not None:
                    span.set_attribute(
                        "watchtower.budget_exposure_micros",
                        attempt_record.budget_exposure_micros,
                    )
                if fallback_from_model is not None:
                    span.set_attribute("watchtower.fallback_from_model", fallback_from_model)
                if tenant_provider_key is not None:
                    completion = await provider.complete(
                        completion_request,
                        api_key=tenant_provider_key,
                    )
                else:
                    completion = await provider.complete(completion_request)
                provider_finished_at = clock()
                span.set_attribute("watchtower.tokens_in", completion.input_tokens)
                span.set_attribute("watchtower.tokens_out", completion.output_tokens)
                if attempt_record is not None:
                    actual_cost = calculate_cost(
                        input_tokens=completion.input_tokens,
                        output_tokens=completion.output_tokens,
                        price=Price(
                            attempt_record.provider,
                            attempt_record.model,
                            attempt_record.input_micros_per_1k,
                            attempt_record.output_micros_per_1k,
                        ),
                        key_source=attempt_record.key_source,
                        markup_bps=attempt_record.markup_bps,
                        platform_fee_micros=attempt_record.platform_fee_micros,
                    )
                    span.set_attribute(
                        "watchtower.provider_cost_micros",
                        actual_cost.provider_cost_micros,
                    )
                    span.set_attribute("watchtower.billed_micros", actual_cost.billed_micros)
            provider_circuit_breakers.success(
                provider_name or "fake",
                tenant_id=str(tenant_id)
                if str(snapshot.get("key_source", "platform")) == "tenant"
                else None,
            )
            await update_breaker_gauges(
                active_settings.redis_url,
                provider_circuit_breakers.snapshot(),
            )
            response_data: dict[str, Any] = {
                "text": completion.text,
                "tool_calls": [
                    {"id": call.id, "name": call.name, "arguments": call.arguments}
                    for call in completion.tool_calls
                ],
                "input_tokens": completion.input_tokens,
                "output_tokens": completion.output_tokens,
                "finish_reason": completion.finish_reason,
            }
            completed = await _persist_step(
                run_id,
                step_id,
                claim_token,
                response_data,
                attempt_record.id if attempt_record else None,
                final=not completion.tool_calls,
                attempt_finished_at=provider_finished_at,
                session_factory=session_factory,
                clock=clock,
                settings=active_settings,
            )
        else:
            call_name = str((pending_call or {}).get("name", ""))
            call_arguments = (pending_call or {}).get("arguments", {})
            if not isinstance(call_arguments, dict):
                tool_result = ToolExecutionResult(
                    content="Tool arguments must be a JSON object",
                    is_error=True,
                )
            elif call_name not in allowed_names:
                tool_result = ToolExecutionResult(
                    content=f"Tool '{call_name}' is not permitted for this run",
                    is_error=True,
                )
            elif call_name not in tools_by_name:
                tool_result = ToolExecutionResult(
                    content=f"Tool '{call_name}' is not registered for this tenant",
                    is_error=True,
                )
            else:
                with step_span(
                    traceparent,
                    action="tool",
                    run_id=str(run_id),
                    tenant_id=str(tenant_id),
                    step_index=step_index,
                    provider=None,
                    model=None,
                ) as span:
                    tool_result = await execute(
                        tools_by_name[call_name],
                        call_arguments,
                        run_id=run_id,
                        step_index=step_index,
                        settings=active_settings,
                    )
                    if tool_result.is_error:
                        span.set_attribute("watchtower.error_class", tool_result.error_class or "")
            if tool_result.is_error and tool_result.error_class == "transient":
                retry_scheduled = await _schedule_tool_retry(
                    run_id,
                    step_id,
                    claim_token,
                    step.attempt,
                    session_factory,
                    settings=active_settings,
                    clock=clock,
                )
                if retry_scheduled:
                    return True
            response_data = {
                "content": tool_result.content,
                "is_error": tool_result.is_error,
            }
            completed = await _persist_step(
                run_id,
                step_id,
                claim_token,
                response_data,
                None,
                final=False,
                session_factory=session_factory,
                clock=clock,
                settings=active_settings,
            )
    except ProviderError as error:
        breaker_tenant_id = (
            str(tenant_id) if str(snapshot.get("key_source", "platform")) == "tenant" else None
        )
        if error.kind in {"transient", "rate_limited"}:
            provider_circuit_breakers.transient_failure(
                provider_name or "fake",
                tenant_id=breaker_tenant_id,
            )
        else:
            provider_circuit_breakers.release_probe(
                provider_name or "fake",
                tenant_id=breaker_tenant_id,
            )
        await update_breaker_gauges(
            active_settings.redis_url,
            provider_circuit_breakers.snapshot(),
        )
        await _persist_provider_failure(
            run_id,
            step_id,
            claim_token,
            error,
            attempt_record.id if attempt_record else None,
            session_factory,
            clock=clock,
            settings=active_settings,
        )
        return False
    except asyncio.CancelledError:
        await _release_claim(
            run_id,
            claim_token,
            session_factory,
            settings=active_settings,
        )
        raise
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass

    return completed
