from uuid import uuid4

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

from watchtower.api.auth import require_tenant
from watchtower.api.errors import ApiError
from watchtower.api.schemas import ApiKeyCreated, ApiKeyMetadata
from watchtower.api.tenants import generate_api_key

router = APIRouter(prefix="/v1/api-keys", tags=["api-keys"])


@router.get("", response_model=list[ApiKeyMetadata])
async def list_api_keys(request: Request) -> list[ApiKeyMetadata]:
    tenant = await require_tenant(request)
    async with request.app.state.engine.connect() as connection:
        result = await connection.execute(
            text(
                """
                SELECT id, key_prefix, created_at, revoked_at
                FROM api_keys
                WHERE tenant_id = :tenant_id
                ORDER BY created_at, id
                """
            ),
            {"tenant_id": tenant.id},
        )
        return [ApiKeyMetadata.model_validate(row) for row in result.mappings()]


@router.post("", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    request: Request,
) -> ApiKeyCreated:
    tenant = await require_tenant(request)
    api_key_id = uuid4()
    api_key, key_prefix, key_hash = generate_api_key()
    async with request.app.state.engine.begin() as connection:
        await connection.execute(
            text(
                """
                INSERT INTO api_keys (id, tenant_id, key_prefix, key_hash)
                VALUES (:id, :tenant_id, :key_prefix, :key_hash)
                """
            ),
            {
                "id": api_key_id,
                "tenant_id": tenant.id,
                "key_prefix": key_prefix,
                "key_hash": key_hash,
            },
        )
    return ApiKeyCreated(id=api_key_id, key_prefix=key_prefix, api_key=api_key)


@router.delete("/{api_key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(api_key_id: str, request: Request) -> Response:
    tenant = await require_tenant(request)
    async with request.app.state.engine.begin() as connection:
        result = await connection.execute(
            text(
                """
                UPDATE api_keys
                SET revoked_at = now()
                WHERE id = :id AND tenant_id = :tenant_id AND revoked_at IS NULL
                """
            ),
            {"id": api_key_id, "tenant_id": tenant.id},
        )
        if result.rowcount == 0:
            exists = await connection.scalar(
                text("SELECT 1 FROM api_keys WHERE id = :id AND tenant_id = :tenant_id"),
                {"id": api_key_id, "tenant_id": tenant.id},
            )
            if not exists:
                raise ApiError(404, "not_found", "API key not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
