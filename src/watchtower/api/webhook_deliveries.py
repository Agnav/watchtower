from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import Principal, require_project
from watchtower.db.models import Run, WebhookDelivery
from watchtower.db.session import get_session

router = APIRouter(
    prefix="/v1/projects/{project_id}/webhook-deliveries",
    tags=["webhook deliveries"],
)


@router.get("")
async def list_webhook_deliveries(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_project)],
    status: Annotated[Literal["pending", "delivered", "failed"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[dict[str, object]]:
    statement = (
        select(WebhookDelivery, Run.tenant_id)
        .join(Run, WebhookDelivery.run_id == Run.id)
        .where(Run.project_id == project_id, Run.tenant_id == principal.tenant_id)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(limit)
    )
    if status is not None:
        statement = statement.where(WebhookDelivery.status == status)
    rows = (await session.execute(statement)).all()
    return [
        {
            "delivery_id": delivery.id,
            "event_id": delivery.event_id,
            "run_id": delivery.run_id,
            "tenant_id": tenant_id,
            "status": delivery.status,
            "attempts": delivery.attempts,
            "next_attempt_at": delivery.next_attempt_at,
            "last_error": delivery.last_error,
            "created_at": delivery.created_at,
            "delivered_at": delivery.delivered_at,
        }
        for delivery, tenant_id in rows
    ]
