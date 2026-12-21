import hashlib
import hmac
from dataclasses import dataclass
from uuid import UUID

from fastapi import Request
from sqlalchemy import text

from watchtower.api.errors import ApiError

KEY_PREFIX_LENGTH = 20


@dataclass(frozen=True)
class AuthenticatedTenant:
    id: UUID


def bearer_token(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


async def require_admin(request: Request) -> None:
    expected = request.app.state.settings.admin_token
    presented = bearer_token(request)
    if expected is None:
        raise ApiError(503, "admin_auth_unavailable", "Admin authentication is not configured")
    if presented is None or not hmac.compare_digest(presented.encode(), expected.encode()):
        raise ApiError(401, "unauthorized", "Invalid admin credentials")


async def require_tenant(request: Request) -> AuthenticatedTenant:
    token = bearer_token(request)
    if token is None or not token.startswith("ag_live_"):
        raise ApiError(401, "unauthorized", "Invalid API key")

    prefix = token[:KEY_PREFIX_LENGTH]
    key_hash = hashlib.sha256(token.encode()).hexdigest()
    async with request.app.state.engine.connect() as connection:
        result = await connection.execute(
            text(
                """
                SELECT id, tenant_id, key_hash
                FROM api_keys
                WHERE key_prefix = :key_prefix AND revoked_at IS NULL
                """
            ),
            {"key_prefix": prefix},
        )
        candidates = result.mappings().all()

    for candidate in candidates:
        if hmac.compare_digest(candidate["key_hash"], key_hash):
            return AuthenticatedTenant(id=candidate["tenant_id"])
    raise ApiError(401, "unauthorized", "Invalid API key")
