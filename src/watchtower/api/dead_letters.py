from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import (
    Principal,
    require_active_project,
    require_admin,
    require_project,
)
from watchtower.api.errors import ApiError
from watchtower.db.models import Outbox, Run
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/projects/{project_id}/dead-letters", tags=["dead letters"])


@router.get("")
async def list_dead_letters(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
    _: Annotated[Principal, Depends(require_project)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[dict[str, object]]:
    runs = (
        await session.scalars(
            select(Run)
            .where(
                Run.project_id == project_id,
                Run.tenant_id == principal.tenant_id,
                Run.dead_lettered.is_(True),
                Run.status == "failed",
            )
            .order_by(Run.updated_at.desc())
            .limit(limit)
        )
    ).all()
    return [
        {
            "run_id": run.id,
            "tenant_id": run.tenant_id,
            "status": run.status,
            "error": run.error,
            "created_at": run.created_at,
            "deadline_at": run.deadline_at,
            "replay_count": run.replay_count,
        }
        for run in runs
    ]


@router.post("/{run_id}/replay", status_code=202)
async def replay_dead_letter(
    project_id: UUID,
    run_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
    _: Annotated[Principal, Depends(require_active_project)],
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=255),
    ],
) -> dict[str, object]:
    run = await session.scalar(
        select(Run).where(
            Run.id == run_id,
            Run.project_id == project_id,
            Run.tenant_id == principal.tenant_id,
        ).with_for_update()
    )
    if run is None:
        raise ApiError(404, "not_found", "Run not found")
    if run.last_replay_key == idempotency_key:
        return {"run_id": run.id, "status": run.status, "replayed": False}
    now = datetime.now(UTC)
    if run.cancel_requested or run.status == "cancelled":
        raise ApiError(409, "run_cancelled", "Cancelled runs cannot be replayed")
    if run.deadline_at <= now:
        raise ApiError(409, "run_expired", "Expired runs cannot be replayed")
    if not run.dead_lettered or run.status != "failed":
        raise ApiError(409, "not_replayable", "Run is not an eligible dead letter")

    run.status = "queued"
    run.error = None
    run.dead_lettered = False
    run.replay_count += 1
    run.last_replay_key = idempotency_key
    run.next_attempt_at = None
    run.locked_by = None
    run.locked_until = None
    session.add(
        Outbox(
            topic="advance",
            payload={"run_id": str(run.id)},
            available_at=now,
        )
    )
    await session.commit()
    return {"run_id": run.id, "status": run.status, "replayed": True}
