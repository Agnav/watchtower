from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import Principal, require_admin, require_human
from watchtower.api.errors import ApiError
from watchtower.db.models import ApiKey, AuditLog, Project, Run, WebhookDelivery
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/projects", tags=["projects"])


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    monthly_budget_micros: int | None = Field(default=None, ge=0)
    max_concurrent_runs: int = Field(default=10, ge=1, le=10000)
    submission_rate_limit: int = Field(default=60, ge=1, le=100000)
    submission_rate_window_s: int = Field(default=60, ge=1, le=86400)


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monthly_budget_micros: int | None = Field(default=None, ge=0)
    max_concurrent_runs: int | None = Field(default=None, ge=1, le=10000)
    submission_rate_limit: int | None = Field(default=None, ge=1, le=100000)
    submission_rate_window_s: int | None = Field(default=None, ge=1, le=86400)


def _project_response(project: Project) -> dict[str, object]:
    return {
        "id": str(project.id),
        "name": project.name,
        "monthly_budget_micros": project.monthly_budget_micros,
        "max_concurrent_runs": project.max_concurrent_runs,
        "submission_rate_limit": project.submission_rate_limit,
        "submission_rate_window_s": project.submission_rate_window_s,
        "deleted_at": project.deleted_at.isoformat() if project.deleted_at else None,
    }


@router.get("")
async def list_projects(
    principal: Annotated[Principal, Depends(require_human)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[dict[str, object]]:
    statement = select(Project).where(Project.tenant_id == principal.tenant_id)
    if principal.accessible_project_ids is not None:
        statement = statement.where(Project.id.in_(principal.accessible_project_ids))
    projects = (await session.scalars(statement.order_by(Project.name))).all()
    return [_project_response(project) for project in projects]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreate,
    principal: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, object]:
    project = Project(tenant_id=principal.tenant_id, **body.model_dump())
    session.add(project)
    await session.flush()
    session.add(
        AuditLog(
            tenant_id=principal.tenant_id,
            actor_type="human",
            actor_id=principal.actor_id,
            action="project.created",
            target={"project_id": str(project.id), "name": project.name},
        )
    )
    await session.commit()
    return _project_response(project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    project = await session.scalar(
        select(Project)
        .where(Project.id == project_id, Project.tenant_id == principal.tenant_id)
        .with_for_update()
    )
    if project is None:
        raise ApiError(404, "not_found", "Project not found")
    if project.deleted_at is None:
        now = datetime.now(UTC)
        project.deleted_at = now
        api_keys = await session.scalars(
            select(ApiKey).where(
                ApiKey.project_id == project.id,
                ApiKey.revoked_at.is_(None),
            ).with_for_update()
        )
        for api_key in api_keys:
            api_key.revoked_at = now
        keys = await session.scalars(
            select(Run)
            .where(
                Run.project_id == project.id,
                Run.status.in_(("queued", "running")),
            )
            .with_for_update()
        )
        for run in keys:
            run.cancel_requested = True
            if run.status == "queued":
                run.status = "cancelled"
                run.updated_at = now
        deliveries = await session.scalars(
            select(WebhookDelivery)
            .join(Run, Run.id == WebhookDelivery.run_id)
            .where(Run.project_id == project.id, WebhookDelivery.status == "pending")
        )
        for delivery in deliveries:
            delivery.status = "failed"
            delivery.last_error = "Project archived"
        session.add(
            AuditLog(
                tenant_id=principal.tenant_id,
                actor_type="human",
                actor_id=principal.actor_id,
                action="project.deleted",
                target={"project_id": str(project.id), "name": project.name},
            )
        )
        await session.commit()


@router.patch("/{project_id}")
async def update_project(
    project_id: UUID,
    body: ProjectUpdate,
    principal: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, object]:
    project = await session.scalar(
        select(Project).where(
            Project.id == project_id,
            Project.tenant_id == principal.tenant_id,
            Project.deleted_at.is_(None),
        ).with_for_update()
    )
    if project is None:
        raise ApiError(404, "not_found", "Project not found")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise ApiError(422, "empty_update", "At least one project setting is required")
    for field, value in changes.items():
        setattr(project, field, value)
    session.add(
        AuditLog(
            tenant_id=principal.tenant_id,
            actor_type="human",
            actor_id=principal.actor_id,
            action="project.updated",
            target={"project_id": str(project.id), "fields": list(changes)},
        )
    )
    await session.commit()
    return _project_response(project)
