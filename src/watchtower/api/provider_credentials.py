from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import Principal, require_admin
from watchtower.api.errors import ApiError
from watchtower.core.secrets import SecretConfigurationError, encrypt_secret
from watchtower.db.models import AuditLog, ProviderCredential
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/provider-credentials", tags=["provider credentials"])


class ProviderCredentialInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provider: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    api_key: str = Field(min_length=8, max_length=4096)


class ProviderCredentialMetadata(BaseModel):
    id: UUID
    provider: str
    key_last4: str
    created_at: datetime


@router.put("", response_model=ProviderCredentialMetadata)
async def store_provider_credential(
    body: ProviderCredentialInput,
    request: Request,
    tenant: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProviderCredentialMetadata:
    try:
        encrypted = encrypt_secret(body.api_key, request.app.state.settings.master_key)
    except SecretConfigurationError as error:
        raise ApiError(
            503,
            "credential_storage_unavailable",
            "Provider credential encryption is not configured",
        ) from error
    record = await session.scalar(
        select(ProviderCredential)
        .where(
            ProviderCredential.tenant_id == tenant.id,
            ProviderCredential.provider == body.provider,
        )
        .with_for_update()
    )
    if record is None:
        record = ProviderCredential(
            id=uuid4(),
            tenant_id=tenant.id,
            provider=body.provider,
            encrypted_secret=encrypted,
            key_last4=body.api_key[-4:],
        )
        session.add(record)
    else:
        record.encrypted_secret = encrypted
        record.key_last4 = body.api_key[-4:]
        record.revoked_at = None
    session.add(
        AuditLog(
            tenant_id=tenant.tenant_id,
            actor_type="human",
            actor_id=tenant.actor_id,
            action="credential.changed",
            target={"provider": body.provider},
        )
    )
    await session.commit()
    return ProviderCredentialMetadata(
        id=record.id,
        provider=record.provider,
        key_last4=record.key_last4,
        created_at=record.created_at,
    )


@router.get("", response_model=list[ProviderCredentialMetadata])
async def list_provider_credentials(
    tenant: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ProviderCredentialMetadata]:
    records = (
        await session.scalars(
            select(ProviderCredential)
            .where(
                ProviderCredential.tenant_id == tenant.id,
                ProviderCredential.revoked_at.is_(None),
            )
            .order_by(ProviderCredential.provider)
        )
    ).all()
    return [
        ProviderCredentialMetadata(
            id=item.id,
            provider=item.provider,
            key_last4=item.key_last4,
            created_at=item.created_at,
        )
        for item in records
    ]


@router.delete("/{credential_id}", status_code=204)
async def revoke_provider_credential(
    credential_id: UUID,
    tenant: Annotated[Principal, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    record = await session.scalar(
        select(ProviderCredential).where(
            ProviderCredential.id == credential_id,
            ProviderCredential.tenant_id == tenant.id,
            ProviderCredential.revoked_at.is_(None),
        )
    )
    if record is None:
        raise ApiError(404, "not_found", "Provider credential not found")
    record.revoked_at = datetime.now(UTC)
    session.add(
        AuditLog(
            tenant_id=tenant.tenant_id,
            actor_type="human",
            actor_id=tenant.actor_id,
            action="credential.revoked",
            target={"provider": record.provider},
        )
    )
    await session.commit()
