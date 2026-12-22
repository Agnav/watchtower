from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.db.models import LedgerEntry, ModelAttempt, ModelPrice, Project, Run, Step, Tenant

MICROS_PER_THOUSAND = 1_000
BASIS_POINTS = 10_000


def ceil_div(numerator: int, denominator: int) -> int:
    if numerator < 0 or denominator <= 0:
        raise ValueError("ceil_div requires a non-negative numerator and positive denominator")
    return (numerator + denominator - 1) // denominator


@dataclass(frozen=True)
class Price:
    provider: str
    model: str
    input_micros_per_1k: int
    output_micros_per_1k: int


@dataclass(frozen=True)
class Cost:
    provider_cost_micros: int
    markup_micros: int
    fee_micros: int
    billed_micros: int


def calculate_cost(
    *,
    input_tokens: int,
    output_tokens: int,
    price: Price,
    key_source: str,
    markup_bps: int,
    platform_fee_micros: int,
) -> Cost:
    if min(input_tokens, output_tokens, markup_bps, platform_fee_micros) < 0:
        raise ValueError("token counts, markup, and fees must be non-negative")
    provider_cost = ceil_div(input_tokens * price.input_micros_per_1k, MICROS_PER_THOUSAND)
    provider_cost += ceil_div(output_tokens * price.output_micros_per_1k, MICROS_PER_THOUSAND)
    markup = ceil_div(provider_cost * markup_bps, BASIS_POINTS) if key_source == "platform" else 0
    fee = 0 if key_source == "tenant" else platform_fee_micros
    billed = fee if key_source == "tenant" else provider_cost + markup + fee
    return Cost(provider_cost, markup, fee, billed)


def estimate_input_tokens(messages: list[dict[str, object]]) -> int:
    """Conservative byte-based bound; rejects inputs beyond the supported bound."""
    import json

    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) > 1_048_576:
        raise ValueError("input exceeds the supported billing bound")
    return max(1, len(encoded))


async def reserve_attempt(
    session: AsyncSession,
    *,
    run: Run,
    step: Step,
    provider: str,
    model: str,
    key_source: str,
    messages: list[dict[str, object]],
    max_output_tokens: int,
    markup_bps: int,
    platform_fee_micros: int,
    started_at: datetime,
) -> tuple[ModelAttempt | None, str | None]:
    """Atomically reserve run/month exposure and credits before provider dispatch."""
    tenant = await session.scalar(
        select(Tenant).where(Tenant.id == run.tenant_id).with_for_update()
    )
    if tenant is None:
        return None, "tenant_not_found"
    project = await session.scalar(
        select(Project).where(Project.id == run.project_id, Project.deleted_at.is_(None))
    )
    if project is None:
        return None, "project_unavailable"
    price = await session.scalar(
        select(ModelPrice).where(
            ModelPrice.provider == provider,
            ModelPrice.model == model,
            ModelPrice.enabled.is_(True),
        )
    )
    if price is None:
        return None, "pricing_unavailable"
    try:
        input_bound = estimate_input_tokens(messages)
    except ValueError:
        return None, "input_cost_unbounded"
    estimated_cost = calculate_cost(
        input_tokens=input_bound,
        output_tokens=max_output_tokens,
        price=Price(provider, model, price.input_micros_per_1k, price.output_micros_per_1k),
        key_source=key_source,
        markup_bps=markup_bps,
        platform_fee_micros=platform_fee_micros,
    )
    estimate = (
        estimated_cost.provider_cost_micros
        + estimated_cost.markup_micros
        + estimated_cost.fee_micros
    )
    month_start = started_at.astimezone(UTC).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    project_month_total = await session.scalar(
        select(func.coalesce(func.sum(ModelAttempt.budget_exposure_micros), 0)).where(
            ModelAttempt.project_id == project.id,
            ModelAttempt.started_at >= month_start,
        )
    )
    run_total = await session.scalar(
        select(func.coalesce(func.sum(ModelAttempt.budget_exposure_micros), 0)).where(
            ModelAttempt.run_id == run.id,
        )
    )
    limits = run.config_snapshot.get("limits")
    max_run_cost = limits.get("max_cost_micros") if isinstance(limits, dict) else None
    if isinstance(max_run_cost, int) and int(run_total or 0) + estimate > max_run_cost:
        return None, "budget_exceeded"
    if (
        project.monthly_budget_micros is not None
        and int(project_month_total or 0) + estimate > project.monthly_budget_micros
    ):
        return None, "budget_exceeded"
    balance = int(tenant.balance_micros)
    credit_estimate = estimated_cost.billed_micros
    if balance < credit_estimate:
        return None, "insufficient_balance"
    tenant.balance_micros = balance - credit_estimate
    attempt = ModelAttempt(
        id=uuid4(),
        step_id=step.id,
        run_id=run.id,
        tenant_id=tenant.id,
        project_id=run.project_id,
        attempt=step.attempt,
        provider=provider,
        model=model,
        key_source=key_source,
        input_micros_per_1k=price.input_micros_per_1k,
        output_micros_per_1k=price.output_micros_per_1k,
        markup_bps=markup_bps,
        platform_fee_micros=platform_fee_micros,
        reserved_micros=credit_estimate,
        budget_exposure_micros=estimate,
        started_at=started_at,
    )
    session.add(attempt)
    await session.flush()
    session.add(
        LedgerEntry(
            tenant_id=tenant.id,
            project_id=run.project_id,
            run_id=run.id,
            step_id=step.id,
            attempt_id=attempt.id,
            kind="reserve",
            amount_micros=-credit_estimate,
            balance_before=balance,
            balance_after=balance - credit_estimate,
            details={"estimated": True},
        )
    )
    await session.flush()
    return attempt, None


async def settle_attempt(
    session: AsyncSession,
    *,
    attempt: ModelAttempt,
    input_tokens: int,
    output_tokens: int,
    usage_known: bool,
    successful: bool,
    finished_at: datetime,
) -> Cost | None:
    existing_settlement = await session.scalar(
        select(LedgerEntry.id).where(
            LedgerEntry.attempt_id == attempt.id,
            LedgerEntry.kind == "settle",
        )
    )
    if existing_settlement is not None:
        if attempt.provider_cost_micros is None:
            return None
        return Cost(
            provider_cost_micros=attempt.provider_cost_micros,
            markup_micros=attempt.markup_micros or 0,
            fee_micros=attempt.fee_micros or 0,
            billed_micros=attempt.billed_micros or 0,
        )
    tenant = await session.scalar(
        select(Tenant).where(Tenant.id == attempt.tenant_id).with_for_update()
    )
    if tenant is None:
        return None
    actual = (
        calculate_cost(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            price=Price(
                attempt.provider,
                attempt.model,
                attempt.input_micros_per_1k,
                attempt.output_micros_per_1k,
            ),
            key_source=attempt.key_source,
            markup_bps=attempt.markup_bps,
            platform_fee_micros=attempt.platform_fee_micros,
        )
        if successful and usage_known
        else None
    )
    amount_to_keep = actual.billed_micros if actual is not None and successful else 0
    if actual is not None and actual.billed_micros > attempt.reserved_micros:
        attempt.bound_exceeded = True
    amount_to_keep = min(amount_to_keep, attempt.reserved_micros)
    refund = attempt.reserved_micros - amount_to_keep
    if refund:
        before = int(tenant.balance_micros)
        tenant.balance_micros = before + refund
        session.add(
            LedgerEntry(
                tenant_id=tenant.id,
                project_id=attempt.project_id,
                run_id=attempt.run_id,
                step_id=attempt.step_id,
                attempt_id=attempt.id,
                kind="release",
                amount_micros=refund,
                balance_before=before,
                balance_after=before + refund,
                details={"failed": not successful},
            )
        )
    attempt.reserved_micros = amount_to_keep
    if actual is not None:
        attempt.budget_exposure_micros = (
            actual.provider_cost_micros + actual.markup_micros + actual.fee_micros
        )
    elif usage_known:
        attempt.budget_exposure_micros = 0
    attempt.usage_known = usage_known
    attempt.finished_at = finished_at
    if actual is not None:
        attempt.provider_cost_micros = actual.provider_cost_micros
        attempt.markup_micros = actual.markup_micros
        attempt.fee_micros = actual.fee_micros
        attempt.billed_micros = actual.billed_micros
        session.add(
            LedgerEntry(
                tenant_id=tenant.id,
                project_id=attempt.project_id,
                run_id=attempt.run_id,
                step_id=attempt.step_id,
                attempt_id=attempt.id,
                kind="settle",
                amount_micros=0,
                balance_before=int(tenant.balance_micros),
                balance_after=int(tenant.balance_micros),
                details={"billed_micros": actual.billed_micros},
            )
        )
    return actual
