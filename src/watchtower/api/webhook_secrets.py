import secrets
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import Principal, require_active_project, require_admin, require_project
from watchtower.api.errors import ApiError
from watchtower.core.secrets import SecretConfigurationError, encrypt_secret
from watchtower.db.models import AuditLog, Project
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/projects/{project_id}/webhook-secret", tags=["webhooks"])


class WebhookSecretMetadata(BaseModel):
    configured: bool
    key_last4: str | None
    updated_at: datetime | None


class WebhookSecretCreated(WebhookSecretMetadata):
    secret: str


@router.get("", response_model=WebhookSecretMetadata)
async def get_webhook_secret(
    project_id: UUID,
    tenant: Annotated[Principal, Depends(require_admin)],
    _: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WebhookSecretMetadata:
    record = await session.scalar(select(Project).where(Project.id == project_id))
    if record is None:
        raise ApiError(404, "not_found", "Tenant not found")
    return WebhookSecretMetadata(
        configured=record.webhook_secret_encrypted is not None,
        key_last4=record.webhook_secret_last4,
        updated_at=record.webhook_secret_updated_at,
    )


@router.post("", response_model=WebhookSecretCreated)
async def rotate_webhook_secret(
    project_id: UUID,
    request: Request,
    tenant: Annotated[Principal, Depends(require_admin)],
    _: Annotated[Principal, Depends(require_active_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> WebhookSecretCreated:
    record = await session.scalar(select(Project).where(Project.id == project_id).with_for_update())
    if record is None:
        raise ApiError(404, "not_found", "Tenant not found")
    secret = f"whsec_{secrets.token_urlsafe(32)}"
    try:
        encrypted = encrypt_secret(secret, request.app.state.settings.master_key)
    except SecretConfigurationError as error:
        raise ApiError(
            503,
            "webhook_secret_storage_unavailable",
            "Webhook secret encryption is not configured",
        ) from error
    now = datetime.now(UTC)
    record.webhook_secret_encrypted = encrypted
    record.webhook_secret_last4 = secret[-4:]
    record.webhook_secret_updated_at = now
    session.add(
        AuditLog(
            tenant_id=tenant.tenant_id,
            actor_type="human",
            actor_id=tenant.actor_id,
            action="webhook_secret.rotated",
            target={"project_id": str(project_id)},
        )
    )
    await session.commit()
    return WebhookSecretCreated(
        configured=True,
        key_last4=record.webhook_secret_last4,
        updated_at=now,
        secret=secret,
    )
