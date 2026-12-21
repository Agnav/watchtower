from datetime import UTC, datetime, time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import AuthenticatedTenant, require_admin, require_tenant
from watchtower.api.errors import ApiError
from watchtower.db.models import LedgerEntry, ModelAttempt, ModelPrice, Tenant
from watchtower.db.session import get_session

router = APIRouter(tags=["billing"])


def _period_string(value: object) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


class ModelPriceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=128)
    tier: str = Field(default="default", min_length=1, max_length=64)
    priority: int = Field(default=0, ge=0)
    input_micros_per_1k: int = Field(ge=0, le=9_000_000_000_000_000)
    output_micros_per_1k: int = Field(ge=0, le=9_000_000_000_000_000)
    enabled: bool = True


class TopUpInput(BaseModel):
    amount_micros: int = Field(gt=0, le=9_000_000_000_000_000)
    reason: str = Field(min_length=1, max_length=500)


class TenantBudgetInput(BaseModel):
    monthly_budget_micros: int | None = Field(default=None, ge=0)


@router.put("/v1/admin/model-prices", status_code=status.HTTP_200_OK)
async def upsert_model_price(
    body: ModelPriceInput,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[None, Depends(require_admin)],
) -> dict[str, object]:
    price = await session.scalar(
        select(ModelPrice).where(
            ModelPrice.provider == body.provider,
            ModelPrice.model == body.model,
        )
    )
    if price is None:
        price = ModelPrice(id=uuid4(), **body.model_dump())
        session.add(price)
    else:
        for field, value in body.model_dump().items():
            setattr(price, field, value)
    await session.commit()
    return body.model_dump()


@router.get("/v1/model-prices")
async def list_model_prices(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[AuthenticatedTenant, Depends(require_tenant)],
) -> list[dict[str, object]]:
    prices = (
        await session.scalars(
            select(ModelPrice)
            .where(ModelPrice.enabled.is_(True))
            .order_by(ModelPrice.priority, ModelPrice.tier)
        )
    ).all()
    return [
        {
            "provider": item.provider,
            "model": item.model,
            "tier": item.tier,
            "priority": item.priority,
            "input_micros_per_1k": item.input_micros_per_1k,
            "output_micros_per_1k": item.output_micros_per_1k,
        }
        for item in prices
    ]


@router.post("/v1/admin/tenants/{tenant_id}/top-ups", status_code=status.HTTP_201_CREATED)
async def top_up(
    tenant_id: UUID,
    body: TopUpInput,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[None, Depends(require_admin)],
) -> dict[str, int]:
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise ApiError(404, "not_found", "Tenant not found")
    before = int(tenant.balance_micros)
    if before + body.amount_micros > 9_000_000_000_000_000:
        raise ApiError(
            422,
            "balance_limit_exceeded",
            "Tenant balance exceeds the supported maximum",
        )
    tenant.balance_micros = before + body.amount_micros
    session.add(
        LedgerEntry(
            id=uuid4(),
            tenant_id=tenant.id,
            kind="top_up",
            amount_micros=body.amount_micros,
            balance_before=before,
            balance_after=before + body.amount_micros,
            details={"reason": body.reason},
        )
    )
    await session.commit()
    return {"balance_micros": before + body.amount_micros}


@router.put("/v1/admin/tenants/{tenant_id}/budget")
async def set_tenant_budget(
    tenant_id: UUID,
    body: TenantBudgetInput,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[None, Depends(require_admin)],
) -> dict[str, int | None]:
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise ApiError(404, "not_found", "Tenant not found")
    tenant.monthly_budget_micros = body.monthly_budget_micros
    await session.commit()
    return {"monthly_budget_micros": tenant.monthly_budget_micros}


@router.get("/v1/usage")
async def usage(
    tenant: Annotated[AuthenticatedTenant, Depends(require_tenant)],
    session: Annotated[AsyncSession, Depends(get_session)],
    group_by: Annotated[Literal["day", "model"], Query()] = "day",
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, object]:
    start_at = start or datetime.combine(datetime.now(UTC).date().replace(day=1), time.min, UTC)
    end_at = end or datetime.now(UTC)
    if start_at.tzinfo is None or end_at.tzinfo is None or end_at <= start_at:
        raise ApiError(422, "invalid_time_range", "Usage range must be ordered UTC timestamps")
    group_expr = (
        func.date_trunc("day", ModelAttempt.started_at) if group_by == "day" else ModelAttempt.model
    )
    statement = (
        select(
            group_expr.label("period"),
            func.coalesce(func.sum(ModelAttempt.provider_cost_micros), 0),
            func.coalesce(func.sum(ModelAttempt.markup_micros), 0),
            func.coalesce(func.sum(ModelAttempt.fee_micros), 0),
            func.coalesce(func.sum(ModelAttempt.billed_micros), 0),
            func.count(func.distinct(ModelAttempt.run_id)),
        )
        .where(
            ModelAttempt.tenant_id == tenant.id,
            ModelAttempt.started_at >= start_at,
            ModelAttempt.started_at < end_at,
            ModelAttempt.usage_known.is_(True),
        )
        .group_by(group_expr)
        .order_by(group_expr)
    )
    rows = (await session.execute(statement)).all()
    tenant_record = await session.get(Tenant, tenant.id)
    unresolved = await session.scalar(
        select(func.coalesce(func.sum(ModelAttempt.budget_exposure_micros), 0)).where(
            ModelAttempt.tenant_id == tenant.id,
            ModelAttempt.started_at >= start_at,
            ModelAttempt.started_at < end_at,
            ModelAttempt.usage_known.is_(False),
        )
    )
    return {
        "group_by": group_by,
        "balance_micros": int(tenant_record.balance_micros) if tenant_record else 0,
        "monthly_budget_micros": (tenant_record.monthly_budget_micros if tenant_record else None),
        "items": [
            {
                "period": _period_string(item[0]),
                "provider_cost_micros": int(item[1]),
                "markup_micros": int(item[2]),
                "fee_micros": int(item[3]),
                "billed_micros": int(item[4]),
                "run_count": int(item[5]),
            }
            for item in rows
        ],
        "unresolved_estimated_exposure_micros": int(unresolved or 0),
    }
