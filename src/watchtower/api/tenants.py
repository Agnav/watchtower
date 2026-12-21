import hashlib
import secrets
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import KEY_PREFIX_LENGTH, require_admin
from watchtower.api.schemas import TenantCreate, TenantCreated
from watchtower.db.models import ApiKey, Tenant
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/admin/tenants", tags=["admin"])


def generate_api_key() -> tuple[str, str, str]:
    api_key = f"ag_live_{secrets.token_urlsafe(32)}"
    key_prefix = api_key[:KEY_PREFIX_LENGTH]
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
    return api_key, key_prefix, key_hash


@router.post("", response_model=TenantCreated, status_code=status.HTTP_201_CREATED)
async def create_tenant(
    body: TenantCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[None, Depends(require_admin)],
) -> TenantCreated:
    tenant_id = uuid4()
    api_key_id = uuid4()
    api_key, key_prefix, key_hash = generate_api_key()
    tenant = Tenant(id=tenant_id, name=body.name)
    session.add(tenant)
    await session.flush()
    session.add(
        ApiKey(
            id=api_key_id,
            tenant_id=tenant_id,
            key_prefix=key_prefix,
            key_hash=key_hash,
        )
    )
    await session.commit()
    return TenantCreated(
        tenant_id=tenant_id,
        name=body.name,
        api_key_id=api_key_id,
        api_key=api_key,
    )
