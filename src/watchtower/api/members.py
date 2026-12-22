from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from watchtower.api.auth import Principal, require_admin
from watchtower.api.errors import ApiError
from watchtower.db.models import (
    AuditLog,
    InvitationAccess,
    MemberAccess,
    Project,
    ProjectMember,
    Tenant,
)
from watchtower.db.session import get_session

router = APIRouter(tags=["members"])


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str = Field(min_length=3, max_length=320)
    role: Literal["admin", "member"]
    scope: Literal["all_projects", "selected_projects"] = "all_projects"
    project_ids: list[UUID] = Field(default_factory=list, max_length=100)


class MemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["admin", "member"] | None = None
    scope: Literal["all_projects", "selected_projects"] | None = None
    project_ids: list[UUID] | None = Field(default=None, max_length=100)


def _role(membership: object) -> str | None:
    role = getattr(membership, "role", None)
    slug = getattr(role, "slug", None)
    if isinstance(slug, str):
        return slug
    role_slug = getattr(membership, "role_slug", None)
    return role_slug if isinstance(role_slug, str) else None


async def _validate_project_ids(
    session: AsyncSession, tenant_id: UUID, project_ids: list[UUID]
) -> list[UUID]:
    if len(set(project_ids)) != len(project_ids):
        raise ApiError(422, "duplicate_project", "Project IDs must be unique")
    valid = set(
        (
            await session.scalars(
                select(Project.id).where(
                    Project.tenant_id == tenant_id,
                    Project.id.in_(project_ids),
                    Project.deleted_at.is_(None),
                )
            )
        ).all()
    )
    if valid != set(project_ids):
        raise ApiError(404, "not_found", "One or more projects were not found")
    return project_ids


@router.get("/v1/members")
async def list_members(
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[dict[str, object]]:
    tenant = await session.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise ApiError(404, "not_found", "Organization not found")
    memberships = await run_in_threadpool(
        request.app.state.identity_provider.memberships,
        organization_id=tenant.workos_org_id,
    )
    result: list[dict[str, object]] = []
    for membership in memberships:
        if (
            getattr(membership, "organization_id", None) != tenant.workos_org_id
            or getattr(membership, "status", None) != "active"
        ):
            continue
        user_id = getattr(membership, "user_id", None)
        if not isinstance(user_id, str):
            continue
        access = await session.get(MemberAccess, (tenant.id, user_id))
        project_ids = (
            await session.scalars(
                select(ProjectMember.project_id)
                .join(Project, Project.id == ProjectMember.project_id)
                .where(
                    ProjectMember.workos_user_id == user_id,
                    Project.tenant_id == tenant.id,
                )
            )
        ).all()
        result.append(
            {
                "user_id": user_id,
                "role": _role(membership),
                "scope": access.scope if access else "all_projects",
                "project_ids": [str(item) for item in project_ids],
            }
        )
    return result


@router.post("/v1/invitations", status_code=201)
async def create_invitation(
    request: Request,
    body: InvitationCreate,
    principal: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, object]:
    tenant = await session.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise ApiError(404, "not_found", "Organization not found")
    project_ids = body.project_ids
    if body.role == "admin":
        scope = "all_projects"
        project_ids = []
    else:
        scope = body.scope
        if scope == "all_projects" and project_ids:
            raise ApiError(422, "invalid_project_scope", "all_projects must not list projects")
        if scope == "selected_projects":
            if not project_ids:
                raise ApiError(422, "empty_project_scope", "Select at least one project")
            project_ids = await _validate_project_ids(session, tenant.id, project_ids)
    invitation = await run_in_threadpool(
        request.app.state.identity_provider.send_invitation,
        email=body.email,
        organization_id=tenant.workos_org_id,
        role=body.role,
        inviter_user_id=principal.actor_id,
    )
    invitation_id = getattr(invitation, "id", None)
    if not isinstance(invitation_id, str):
        raise ApiError(502, "identity_response_invalid", "WorkOS returned an invalid invitation")
    session.add(
        InvitationAccess(
            workos_invitation_id=invitation_id,
            tenant_id=tenant.id,
            scope=scope,
            project_ids=[str(item) for item in project_ids],
        )
    )
    session.add(
        AuditLog(
            tenant_id=tenant.id,
            actor_type="human",
            actor_id=principal.actor_id,
            action="member.invited",
            target={"invitation_id": invitation_id, "role": body.role, "scope": scope},
        )
    )
    await session.commit()
    return {"id": invitation_id, "email": body.email, "role": body.role, "scope": scope}


@router.patch("/v1/members/{user_id}")
async def update_member(
    user_id: str,
    body: MemberUpdate,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, object]:
    tenant = await session.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise ApiError(404, "not_found", "Organization not found")
    provider = request.app.state.identity_provider
    memberships = await run_in_threadpool(
        provider.memberships, user_id=user_id, organization_id=tenant.workos_org_id
    )
    membership = next(
        (
            item
            for item in memberships
            if getattr(item, "organization_id", None) == tenant.workos_org_id
            and getattr(item, "status", None) == "active"
        ),
        None,
    )
    if membership is None:
        raise ApiError(404, "not_found", "Member not found")
    previous_role = _role(membership)
    if body.role is not None and body.role != previous_role:
        if previous_role == "admin":
            admins = await run_in_threadpool(
                provider.memberships, organization_id=tenant.workos_org_id
            )
            admin_count = sum(
                1
                for item in admins
                if getattr(item, "organization_id", None) == tenant.workos_org_id
                and getattr(item, "status", None) == "active"
                and _role(item) == "admin"
            )
            if admin_count <= 1:
                raise ApiError(409, "last_admin", "The last organization admin cannot be demoted")
        await run_in_threadpool(
            provider.update_membership_role,
            membership_id=membership.id,
            role=body.role,
        )
    access = await session.get(MemberAccess, (tenant.id, user_id))
    scope = body.scope or (access.scope if access else "all_projects")
    project_ids = body.project_ids
    if body.role == "admin":
        scope, project_ids = "all_projects", []
    if scope == "selected_projects":
        if project_ids is None and access is None:
            raise ApiError(422, "empty_project_scope", "Select at least one project")
        if project_ids is not None:
            project_ids = await _validate_project_ids(session, tenant.id, project_ids)
    else:
        project_ids = []
    if access is None:
        access = MemberAccess(tenant_id=tenant.id, workos_user_id=user_id, scope=scope)
        session.add(access)
    else:
        access.scope = scope
    await session.execute(
        delete(ProjectMember).where(
            ProjectMember.workos_user_id == user_id,
            ProjectMember.project_id.in_(
                select(Project.id).where(Project.tenant_id == tenant.id)
            ),
        )
    )
    for project_id in project_ids or []:
        session.add(ProjectMember(project_id=project_id, workos_user_id=user_id))
    session.add(
        AuditLog(
            tenant_id=tenant.id,
            actor_type="human",
            actor_id=principal.actor_id,
            action="member.access_changed",
            target={
                "user_id": user_id,
                "role": body.role or previous_role,
                "scope": scope,
                "project_ids": [str(item) for item in project_ids or []],
            },
        )
    )
    await session.commit()
    return {"user_id": user_id, "role": body.role or previous_role, "scope": scope}


@router.delete("/v1/members/{user_id}", status_code=204)
async def remove_member(
    user_id: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    tenant = await session.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise ApiError(404, "not_found", "Organization not found")
    provider = request.app.state.identity_provider
    memberships = await run_in_threadpool(
        provider.memberships, user_id=user_id, organization_id=tenant.workos_org_id
    )
    membership = next(
        (
            item
            for item in memberships
            if getattr(item, "organization_id", None) == tenant.workos_org_id
            and getattr(item, "status", None) == "active"
        ),
        None,
    )
    if membership is None:
        raise ApiError(404, "not_found", "Member not found")
    if _role(membership) == "admin":
        all_members = await run_in_threadpool(
            provider.memberships, organization_id=tenant.workos_org_id
        )
        admin_count = sum(
            1
            for item in all_members
            if getattr(item, "organization_id", None) == tenant.workos_org_id
            and getattr(item, "status", None) == "active"
            and _role(item) == "admin"
        )
        if admin_count <= 1:
            raise ApiError(409, "last_admin", "The last organization admin cannot be removed")
    await run_in_threadpool(provider.remove_membership, membership.id)
    await session.execute(
        delete(ProjectMember).where(
            ProjectMember.workos_user_id == user_id,
            ProjectMember.project_id.in_(
                select(Project.id).where(Project.tenant_id == tenant.id)
            ),
        )
    )
    await session.execute(
        delete(MemberAccess).where(
            MemberAccess.tenant_id == tenant.id,
            MemberAccess.workos_user_id == user_id,
        )
    )
    session.add(
        AuditLog(
            tenant_id=tenant.id,
            actor_type="human",
            actor_id=principal.actor_id,
            action="member.removed",
            target={"user_id": user_id},
        )
    )
    await session.commit()
