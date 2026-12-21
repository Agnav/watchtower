import hashlib
import secrets
from uuid import uuid4

from fastapi import APIRouter, Request, status
from sqlalchemy import text

from watchtower.api.auth import KEY_PREFIX_LENGTH, require_admin
from watchtower.api.schemas import TenantCreate, TenantCreated

router = APIRouter(prefix="/v1/admin/tenants", tags=["admin"])


def generate_api_key() -> tuple[str, str, str]:
    api_key = f"ag_live_{secrets.token_urlsafe(32)}"
    key_prefix = api_key[:KEY_PREFIX_LENGTH]
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
    return api_key, key_prefix, key_hash


@router.post("", response_model=TenantCreated, status_code=status.HTTP_201_CREATED)
async def create_tenant(body: TenantCreate, request: Request) -> TenantCreated:
    await require_admin(request)
    tenant_id = uuid4()
    api_key_id = uuid4()
    api_key, key_prefix, key_hash = generate_api_key()
    async with request.app.state.engine.begin() as connection:
        await connection.execute(
            text(
                """
            INSERT INTO tenants (id, name)
            VALUES (:id, :name)
            """
            ),
            {"id": tenant_id, "name": body.name},
        )
        await connection.execute(
            text(
                """
            INSERT INTO api_keys (id, tenant_id, key_prefix, key_hash)
            VALUES (:id, :tenant_id, :key_prefix, :key_hash)
            """
            ),
            {
                "id": api_key_id,
                "tenant_id": tenant_id,
                "key_prefix": key_prefix,
                "key_hash": key_hash,
            },
        )
    return TenantCreated(
        tenant_id=tenant_id,
        name=body.name,
        api_key_id=api_key_id,
        api_key=api_key,
    )
