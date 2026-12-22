from datetime import UTC, datetime, time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import Principal, require_project
from watchtower.api.errors import ApiError
from watchtower.db.models import ModelAttempt
from watchtower.db.session import get_session

router = APIRouter(tags=["usage"])


def _period_string(value: object) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


@router.get("/v1/projects/{project_id}/usage")
async def usage(
    project_id: UUID,
    tenant: Annotated[Principal, Depends(require_project)],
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
            ModelAttempt.project_id == project_id,
            ModelAttempt.started_at >= start_at,
            ModelAttempt.started_at < end_at,
            ModelAttempt.usage_known.is_(True),
        )
        .group_by(group_expr)
        .order_by(group_expr)
    )
    rows = (await session.execute(statement)).all()
    unresolved = await session.scalar(
        select(func.coalesce(func.sum(ModelAttempt.budget_exposure_micros), 0)).where(
            ModelAttempt.project_id == project_id,
            ModelAttempt.started_at >= start_at,
            ModelAttempt.started_at < end_at,
            ModelAttempt.usage_known.is_(False),
        )
    )
    return {
        "group_by": group_by,
        "monthly_budget_micros": None,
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
