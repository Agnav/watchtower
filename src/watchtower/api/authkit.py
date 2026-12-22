import secrets
from typing import Annotated
from uuid import UUID, uuid4

import jwt
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from watchtower.api.auth import Principal, require_human
from watchtower.api.errors import ApiError
from watchtower.db.models import (
    InvitationAccess,
    MemberAccess,
    OnboardingLock,
    Project,
    ProjectMember,
    Tenant,
)
from watchtower.db.session import get_session

router = APIRouter(tags=["authentication"])


def _cookie(response: Response, request: Request, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=request.app.state.settings.session_cookie_secure,
        samesite="lax",
        path="/",
    )


def _claim(value: object, name: str) -> str:
    result = getattr(value, name, None)
    if not isinstance(result, str):
        raise ApiError(502, "identity_response_invalid", "WorkOS returned an invalid response")
    return result


@router.get("/auth/login", include_in_schema=False)
async def login(request: Request) -> RedirectResponse:
    provider = request.app.state.identity_provider
    if provider is None:
        raise ApiError(503, "identity_unavailable", "WorkOS is not configured")
    state = secrets.token_urlsafe(32)
    url = await run_in_threadpool(provider.login_url, state=state)
    response = RedirectResponse(url, status_code=302)
    _cookie(response, request, "watchtower_oauth_state", state, 600)
    return response


@router.get("/auth/callback", include_in_schema=False)
async def callback(
    request: Request,
    code: Annotated[str, Query(min_length=1)],
    state: Annotated[str, Query(min_length=1)],
    session: Annotated[AsyncSession, Depends(get_session)],
    invitation_token: str | None = None,
) -> RedirectResponse:
    if not secrets.compare_digest(request.cookies.get("watchtower_oauth_state", ""), state):
        raise ApiError(400, "invalid_oauth_state", "Authentication state did not match")
    provider = request.app.state.identity_provider
    if provider is None:
        raise ApiError(503, "identity_unavailable", "WorkOS is not configured")
    auth = await run_in_threadpool(
        provider.authenticate, code=code, invitation_token=invitation_token
    )
    user = getattr(auth, "user", None)
    user_id = _claim(user, "id")
    email = _claim(user, "email")
    org_id = getattr(auth, "organization_id", None)
    sealed_session = _claim(auth, "sealed_session")
    refresh_token = _claim(auth, "refresh_token")
    memberships = await run_in_threadpool(provider.memberships, user_id=user_id)

    if invitation_token:
        invitation = await run_in_threadpool(provider.invitation, invitation_token)
        invitation_id = _claim(invitation, "id")
        invitation_access = await session.get(InvitationAccess, invitation_id)
        if invitation_access is None:
            raise ApiError(403, "invalid_invitation", "Invitation is not recognized by Watchtower")
        tenant = await session.scalar(
            select(Tenant).where(Tenant.id == invitation_access.tenant_id)
        )
        if tenant is None or tenant.workos_org_id != org_id:
            raise ApiError(403, "invalid_invitation", "Invitation organization mismatch")
        access = await session.get(MemberAccess, (tenant.id, user_id))
        if access is None:
            access = MemberAccess(
                tenant_id=tenant.id,
                workos_user_id=user_id,
                scope=invitation_access.scope,
            )
            session.add(access)
        else:
            access.scope = invitation_access.scope
        if invitation_access.scope == "selected_projects":
            projects = (
                await session.scalars(
                    select(Project.id).where(
                        Project.tenant_id == tenant.id,
                        Project.id.in_([UUID(item) for item in invitation_access.project_ids]),
                        Project.deleted_at.is_(None),
                    )
                )
            ).all()
            for project_id in projects:
                session.add(ProjectMember(project_id=project_id, workos_user_id=user_id))
        await session.delete(invitation_access)
        await session.commit()

    if not memberships and not org_id:
        await session.execute(
            postgres_insert(OnboardingLock)
            .values(workos_user_id=user_id)
            .on_conflict_do_nothing(index_elements=[OnboardingLock.workos_user_id])
        )
        await session.flush()
        await session.scalar(
            select(OnboardingLock).where(OnboardingLock.workos_user_id == user_id).with_for_update()
        )
        tenant = await session.scalar(select(Tenant).where(Tenant.created_by_user_id == user_id))
        if tenant is None:
            organization_id = await run_in_threadpool(
                provider.create_organization,
                name=f"{email.split('@', 1)[0]}'s organization",
                user_id=user_id,
            )
            organization_memberships = await run_in_threadpool(
                provider.memberships,
                user_id=user_id,
                organization_id=organization_id,
            )
            if not any(
                getattr(membership, "status", None) == "active"
                for membership in organization_memberships
            ):
                await run_in_threadpool(
                    provider.add_membership,
                    user_id=user_id,
                    organization_id=organization_id,
                    role="admin",
                )
            tenant = Tenant(
                id=uuid4(),
                name=f"{email.split('@', 1)[0]}'s organization",
                workos_org_id=organization_id,
                created_by_user_id=user_id,
            )
            session.add(tenant)
            await session.flush()
            session.add(Project(tenant_id=tenant.id, name="Default"))
            session.add(
                MemberAccess(tenant_id=tenant.id, workos_user_id=user_id, scope="all_projects")
            )
            await session.commit()
        refreshed = await run_in_threadpool(
            provider.refresh_session,
            refresh_token=refresh_token,
            organization_id=tenant.workos_org_id,
        )
        sealed_session = _claim(refreshed, "sealed_session")

    response = RedirectResponse(request.app.state.settings.workos_frontend_url, status_code=303)
    _cookie(response, request, "wos_session", sealed_session, 86400)
    response.delete_cookie("watchtower_oauth_state", path="/")
    return response


@router.post("/auth/logout", include_in_schema=False)
async def logout(request: Request) -> RedirectResponse:
    token = request.cookies.get("wos_session")
    provider = request.app.state.identity_provider
    response = RedirectResponse(request.app.state.settings.workos_frontend_url, status_code=303)
    response.delete_cookie("wos_session", path="/")
    if token and provider is not None:
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
            session_id = claims.get("sid")
            if isinstance(session_id, str):
                url = await run_in_threadpool(
                    provider.logout_url,
                    session_id=session_id,
                    return_to=request.app.state.settings.workos_frontend_url,
                )
                return RedirectResponse(url, status_code=303)
        except Exception:
            pass
    return response


@router.get("/v1/me")
async def me(
    principal: Annotated[Principal, Depends(require_human)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, object]:
    tenant = await session.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise ApiError(404, "not_found", "Organization not found")
    projects = (
        await session.scalars(
            select(Project)
            .where(
                Project.tenant_id == tenant.id,
                Project.deleted_at.is_(None),
            )
            .order_by(Project.name)
        )
    ).all()
    return {
        "tenant_id": str(tenant.id),
        "organization_name": tenant.name,
        "user_id": principal.actor_id,
        "role": principal.role,
        "accessible_project_ids": (
            [str(project_id) for project_id in principal.accessible_project_ids]
            if principal.accessible_project_ids is not None
            else [str(project.id) for project in projects]
        ),
        "projects": [
            {"id": str(project.id), "name": project.name}
            for project in projects
            if principal.accessible_project_ids is None
            or project.id in principal.accessible_project_ids
        ],
    }
