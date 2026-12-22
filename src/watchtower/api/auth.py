import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import jwt
from fastapi import Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from watchtower.api.errors import ApiError
from watchtower.db.models import ApiKey, MemberAccess, Project, ProjectMember, Tenant
from watchtower.db.session import get_session

KEY_PREFIX_LENGTH = 20


@dataclass(frozen=True)
class Principal:
    tenant_id: UUID
    actor_type: Literal["human", "api_key"]
    actor_id: str
    role: str
    accessible_project_ids: frozenset[UUID] | None
    project_id: UUID | None = None

    @property
    def id(self) -> UUID:
        """Compatibility shorthand for tenant-owned organization records."""
        return self.tenant_id


def bearer_token(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if separator and scheme.lower() == "bearer" and token.strip():
        return token.strip()
    return None


def _membership_role(membership: object) -> str | None:
    role_slug = getattr(membership, "role_slug", None)
    if isinstance(role_slug, str):
        return role_slug
    role = getattr(membership, "role", None)
    role_slug = getattr(role, "slug", None)
    if isinstance(role_slug, str):
        return role_slug
    roles = getattr(membership, "roles", None) or []
    for item in roles:
        role_slug = getattr(item, "slug", None)
        if isinstance(role_slug, str):
            return role_slug
    return None


async def _active_membership(
    request: Request, *, user_id: str, organization_id: str
) -> object | None:
    provider = request.app.state.identity_provider
    if provider is None:
        raise ApiError(503, "identity_unavailable", "WorkOS is not configured")
    try:
        memberships = await run_in_threadpool(
            provider.memberships,
            user_id=user_id,
            organization_id=organization_id,
        )
    except Exception as error:
        raise ApiError(
            503, "identity_unavailable", "Could not verify WorkOS organization membership"
        ) from error
    return next(
        (
            item
            for item in memberships
            if getattr(item, "user_id", None) == user_id
            and getattr(item, "organization_id", None) == organization_id
            and getattr(item, "status", None) == "active"
        ),
        None,
    )


async def _verify_human_token(request: Request, token: str) -> dict[str, object]:
    settings = request.app.state.settings
    jwks = request.app.state.jwks_client
    if not settings.workos_issuer or jwks is None:
        raise ApiError(503, "identity_unavailable", "WorkOS token verification is not configured")
    try:
        signing_key = await run_in_threadpool(jwks.get_signing_key_from_jwt, token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=settings.workos_issuer,
            options={"require": ["sub", "exp", "iss"], "verify_aud": False},
        )
        if claims.get("client_id") != settings.workos_client_id:
            raise jwt.InvalidTokenError("JWT client_id does not match this application")
        if int(claims["exp"]) <= int(datetime.now(UTC).timestamp()):
            raise jwt.ExpiredSignatureError
        return claims
    except (jwt.PyJWTError, KeyError, ValueError) as error:
        raise ApiError(401, "unauthorized", "Invalid WorkOS session") from error


async def require_principal(
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Principal:
    token = bearer_token(request)
    if token is None:
        sealed_session = request.cookies.get("wos_session")
        provider = request.app.state.identity_provider
        if sealed_session is None:
            raise ApiError(401, "unauthorized", "Authentication is required")
        if provider is None:
            raise ApiError(503, "identity_unavailable", "WorkOS is not configured")
        try:
            workos_session = await run_in_threadpool(
                provider.client.user_management.load_sealed_session,
                sealed_session=sealed_session,
                cookie_password=request.app.state.settings.workos_cookie_password,
            )
            session_result = await run_in_threadpool(workos_session.authenticate)
            if not session_result.authenticated:
                refresh_result = await run_in_threadpool(workos_session.refresh)
                if not refresh_result.authenticated:
                    raise ApiError(401, "unauthorized", "WorkOS session expired")
                sealed_session = refresh_result.sealed_session
                response.set_cookie(
                    "wos_session",
                    sealed_session,
                    max_age=86400,
                    httponly=True,
                    secure=request.app.state.settings.session_cookie_secure,
                    samesite="lax",
                    path="/",
                )
            unsealed = workos_session.unseal_data(
                sealed_session, request.app.state.settings.workos_cookie_password
            )
            token = unsealed["access_token"]
        except ApiError:
            raise
        except Exception as error:
            raise ApiError(401, "unauthorized", "Invalid WorkOS session") from error
    if token is None:
        raise ApiError(401, "unauthorized", "Authentication is required")

    if token.startswith("ag_live_"):
        prefix = token[:KEY_PREFIX_LENGTH]
        key_hash = hashlib.sha256(token.encode()).hexdigest()
        candidates = (
            await session.scalars(
                select(ApiKey).where(ApiKey.key_prefix == prefix, ApiKey.revoked_at.is_(None))
            )
        ).all()
        key = next(
            (item for item in candidates if hmac.compare_digest(item.key_hash, key_hash)), None
        )
        if key is None:
            raise ApiError(401, "unauthorized", "Invalid API key")
        project = await session.scalar(
            select(Project).where(Project.id == key.project_id, Project.deleted_at.is_(None))
        )
        if project is None:
            raise ApiError(401, "unauthorized", "API key project is unavailable")
        key.last_used_at = datetime.now(UTC)
        await session.commit()
        return Principal(
            tenant_id=key.tenant_id,
            actor_type="api_key",
            actor_id=str(key.id),
            role="client",
            accessible_project_ids=frozenset({key.project_id}),
            project_id=key.project_id,
        )

    claims = await _verify_human_token(request, token)
    workos_org_id = claims.get("org_id")
    user_id = claims.get("sub")
    role_claim = claims.get("role")
    role = role_claim if isinstance(role_claim, str) else None
    if not isinstance(workos_org_id, str) or not isinstance(user_id, str):
        raise ApiError(401, "organization_required", "Choose an organization to continue")
    tenant = await session.scalar(select(Tenant).where(Tenant.workos_org_id == workos_org_id))
    if tenant is None:
        raise ApiError(403, "organization_not_provisioned", "Organization is not set up")
    membership = await _active_membership(request, user_id=user_id, organization_id=workos_org_id)
    if membership is None:
        raise ApiError(403, "membership_required", "An active organization membership is required")
    role = _membership_role(membership) or role
    if role not in {"admin", "member"}:
        raise ApiError(403, "invalid_role", "WorkOS membership role is not supported")
    access = await session.get(MemberAccess, (tenant.id, user_id))
    if role == "admin":
        accessible: frozenset[UUID] | None = None
    elif access is None:
        accessible = frozenset()
    elif access.scope == "selected_projects":
        rows = await session.scalars(
            select(ProjectMember.project_id)
            .join(Project, Project.id == ProjectMember.project_id)
            .where(
                Project.tenant_id == tenant.id,
                ProjectMember.workos_user_id == user_id,
            )
        )
        accessible: frozenset[UUID] | None = frozenset(rows.all())
    elif access.scope == "all_projects":
        accessible = None
    else:
        accessible = frozenset()
    return Principal(
        tenant_id=tenant.id,
        actor_type="human",
        actor_id=user_id,
        role=role,
        accessible_project_ids=accessible,
    )


async def require_human(
    principal: Annotated[Principal, Depends(require_principal)],
) -> Principal:
    if principal.actor_type != "human":
        raise ApiError(403, "human_session_required", "A WorkOS user session is required")
    return principal


async def require_admin(
    principal: Annotated[Principal, Depends(require_human)],
) -> Principal:
    if principal.role != "admin":
        raise ApiError(403, "admin_required", "Organization admin access is required")
    return principal


async def require_tenant(
    principal: Annotated[Principal, Depends(require_principal)],
) -> Principal:
    return principal


async def require_project(
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Principal:
    project = await session.scalar(
        select(Project).where(
            Project.id == project_id,
            Project.tenant_id == principal.tenant_id,
        )
    )
    if project is None:
        raise ApiError(404, "not_found", "Project not found")
    if (
        principal.accessible_project_ids is not None
        and project_id not in principal.accessible_project_ids
    ):
        raise ApiError(404, "not_found", "Project not found")
    if principal.actor_type == "api_key" and principal.project_id != project_id:
        raise ApiError(404, "not_found", "Project not found")
    return Principal(
        tenant_id=principal.tenant_id,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        role=principal.role,
        accessible_project_ids=principal.accessible_project_ids,
        project_id=project_id,
    )


async def require_active_project(
    principal: Annotated[Principal, Depends(require_project)],
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Principal:
    if principal.actor_type != "human":
        raise ApiError(403, "human_session_required", "A WorkOS user session is required")
    active = await session.scalar(
        select(Project.id).where(
            Project.id == project_id,
            Project.tenant_id == principal.tenant_id,
            Project.deleted_at.is_(None),
        )
    )
    if active is None:
        raise ApiError(404, "not_found", "Project not found")
    return principal


async def require_run_project(
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    project_id: UUID | None = None,
) -> Principal:
    resolved_project_id = principal.project_id if principal.actor_type == "api_key" else project_id
    if resolved_project_id is None:
        raise ApiError(404, "not_found", "Project not found")
    project = await session.scalar(
        select(Project).where(
            Project.id == resolved_project_id,
            Project.tenant_id == principal.tenant_id,
        )
    )
    if project is None or (
        principal.accessible_project_ids is not None
        and resolved_project_id not in principal.accessible_project_ids
    ):
        raise ApiError(404, "not_found", "Project not found")
    if principal.actor_type == "api_key" and project_id not in (None, principal.project_id):
        raise ApiError(404, "not_found", "Project not found")
    return Principal(
        tenant_id=principal.tenant_id,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        role=principal.role,
        accessible_project_ids=principal.accessible_project_ids,
        project_id=resolved_project_id,
    )
