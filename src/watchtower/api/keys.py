import hashlib
import secrets
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import (
    Principal,
    require_active_project,
    require_admin,
    require_project,
)
from watchtower.api.errors import ApiError
from watchtower.api.schemas import ApiKeyCreated, ApiKeyMetadata
from watchtower.db.models import ApiKey, AuditLog
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/projects/{project_id}/api-keys", tags=["api-keys"])


def generate_api_key() -> tuple[str, str, str]:
    api_key = f"ag_live_{secrets.token_urlsafe(32)}"
    key_prefix = api_key[:20]
    return api_key, key_prefix, hashlib.sha256(api_key.encode()).hexdigest()


class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(default="API key", min_length=1, max_length=128)


@router.get("", response_model=list[ApiKeyMetadata])
async def list_api_keys(
    project_id: UUID,
    tenant: Annotated[Principal, Depends(require_admin)],
    _: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ApiKeyMetadata]:
    result = await session.scalars(
        select(ApiKey).where(ApiKey.project_id == project_id).order_by(ApiKey.created_at, ApiKey.id)
    )
    return [
        ApiKeyMetadata.model_validate(api_key, from_attributes=True) for api_key in result.all()
    ]


@router.post("", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    project_id: UUID,
    tenant: Annotated[Principal, Depends(require_admin)],
    _: Annotated[Principal, Depends(require_active_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
    body: ApiKeyCreate | None = None,
) -> ApiKeyCreated:
    body = body or ApiKeyCreate()
    api_key_id = uuid4()
    api_key, key_prefix, key_hash = generate_api_key()
    session.add(
        ApiKey(
            id=api_key_id,
            tenant_id=tenant.tenant_id,
            project_id=project_id,
            name=body.name,
            key_prefix=key_prefix,
            key_hash=key_hash,
            created_by_user_id=tenant.actor_id,
        )
    )
    session.add(
        AuditLog(
            tenant_id=tenant.tenant_id,
            actor_type="human",
            actor_id=tenant.actor_id,
            action="api_key.created",
            target={"api_key_id": str(api_key_id), "project_id": str(project_id)},
        )
    )
    await session.commit()
    return ApiKeyCreated(
        id=api_key_id, name=body.name, key_prefix=key_prefix, api_key=api_key
    )


@router.delete("/{api_key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    api_key_id: UUID,
    project_id: UUID,
    tenant: Annotated[Principal, Depends(require_admin)],
    _: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    api_key = await session.scalar(
        select(ApiKey).where(
            ApiKey.id == api_key_id,
            ApiKey.project_id == project_id,
        )
    )
    if api_key is None:
        raise ApiError(404, "not_found", "API key not found")
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now(UTC)
        session.add(
            AuditLog(
                tenant_id=tenant.tenant_id,
                actor_type="human",
                actor_id=tenant.actor_id,
                action="api_key.revoked",
                target={"api_key_id": str(api_key.id), "project_id": str(project_id)},
            )
        )
        await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
