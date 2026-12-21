from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import AuthenticatedTenant, require_tenant
from watchtower.api.errors import ApiError
from watchtower.api.schemas import ApiKeyCreated, ApiKeyMetadata
from watchtower.api.tenants import generate_api_key
from watchtower.db.models import ApiKey
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/api-keys", tags=["api-keys"])


@router.get("", response_model=list[ApiKeyMetadata])
async def list_api_keys(
    tenant: Annotated[AuthenticatedTenant, Depends(require_tenant)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ApiKeyMetadata]:
    result = await session.scalars(
        select(ApiKey)
        .where(ApiKey.tenant_id == tenant.id)
        .order_by(ApiKey.created_at, ApiKey.id)
    )
    return [
        ApiKeyMetadata.model_validate(api_key, from_attributes=True)
        for api_key in result.all()
    ]


@router.post("", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    tenant: Annotated[AuthenticatedTenant, Depends(require_tenant)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ApiKeyCreated:
    api_key_id = uuid4()
    api_key, key_prefix, key_hash = generate_api_key()
    session.add(
        ApiKey(
            id=api_key_id,
            tenant_id=tenant.id,
            key_prefix=key_prefix,
            key_hash=key_hash,
        )
    )
    await session.commit()
    return ApiKeyCreated(id=api_key_id, key_prefix=key_prefix, api_key=api_key)


@router.delete("/{api_key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    api_key_id: UUID,
    tenant: Annotated[AuthenticatedTenant, Depends(require_tenant)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    api_key = await session.scalar(
        select(ApiKey).where(
            ApiKey.id == api_key_id,
            ApiKey.tenant_id == tenant.id,
        )
    )
    if api_key is None:
        raise ApiError(404, "not_found", "API key not found")
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now(UTC)
        await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
