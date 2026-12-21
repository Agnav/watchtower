import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.config import Settings
from watchtower.db.models import ModelAttempt, Outbox, Run, Step, Tool
from watchtower.engine.billing import reserve_attempt, settle_attempt
from watchtower.providers.base import CompletionRequest, Provider, ProviderError
from watchtower.tools.executor import ToolExecutionConfig, ToolExecutionResult, execute_tool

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
) -> None:
    async with session_factory() as session:
        run = await session.scalar(
            select(Run).where(Run.id == run_id, Run.locked_by == claim_token).with_for_update()
        )
        if run is not None:
            run.status = "cancelled" if run.cancel_requested else "queued"
            run.locked_by = None
            run.locked_until = None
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
    session_factory: async_sessionmaker[AsyncSession],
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
        step = await session.scalar(select(Step).where(Step.id == step_id).with_for_update())
        if step is None or step.status != "in_flight":
            return False

        step.status = "completed"
        step.response = response
        step.finished_at = now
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
                    finished_at=now,
                )
                if attempt.bound_exceeded:
                    run.status = "failed"
                    run.error = {
                        "code": "usage_exceeded_budget_bound",
                        "message": "Provider-reported usage exceeded the reserved model cost bound",
                    }
                    step.status = "failed"
                    step.error = dict(run.error)
                    step.finished_at = now
                    run.locked_by = None
                    run.locked_until = None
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
        await session.commit()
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
        run.status = "cancelled" if run.cancel_requested else "failed"
        if not run.cancel_requested:
            run.error = {"code": error.kind, "message": str(error)}
        run.locked_by = None
        run.locked_until = None
        if attempt_id is not None:
            attempt = await session.scalar(
                select(ModelAttempt).where(ModelAttempt.id == attempt_id).with_for_update()
            )
            if attempt is not None:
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


async def _check_dispatch_guards(
    run_id: UUID,
    claim_token: str,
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
        limits = run.config_snapshot.get("limits", {})
        max_steps = limits.get("max_steps") if isinstance(limits, dict) else None
        if run.cancel_requested:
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
        run.locked_by = None
        run.locked_until = None
        await session.commit()
        return False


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
        tenant_id = run.tenant_id
        input_value = run.input
        snapshot = dict(run.config_snapshot)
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
                            Tool.tenant_id == tenant_id,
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
                            Tool.tenant_id == tenant_id,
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
            model_tools = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                }
                for tool in sorted(registered_tools, key=lambda item: item.name)
            ]
            model_policy = snapshot.get("model_policy", {})
            if not isinstance(model_policy, dict):
                model_policy = {}
            provider_name = str(snapshot.get("provider", "fake"))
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
            max_output_tokens = (
                int(policy.get("max_output_tokens", 1024)) if isinstance(policy, dict) else 1024
            )
            key_source = str(snapshot.get("key_source", "platform"))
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
            if attempt_record is None:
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
            completion = await provider.complete(
                CompletionRequest(
                    model=model_name or "fake",
                    messages=messages,
                    tools=model_tools,
                    max_output_tokens=max_output_tokens,
                )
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
                session_factory=session_factory,
                clock=clock,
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
                tool_result = await execute(
                    tools_by_name[call_name],
                    call_arguments,
                    run_id=run_id,
                    step_index=step_index,
                    settings=active_settings,
                )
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
            )
    except ProviderError as error:
        await _persist_provider_failure(
            run_id,
            step_id,
            claim_token,
            error,
            attempt_record.id if attempt_record else None,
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

    return completed
