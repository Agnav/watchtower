from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TenantCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)


class TenantCreated(BaseModel):
    tenant_id: UUID
    name: str
    api_key_id: UUID
    api_key: str


class ApiKeyCreated(BaseModel):
    id: UUID
    key_prefix: str
    api_key: str


class ApiKeyMetadata(BaseModel):
    id: UUID
    key_prefix: str
    created_at: datetime
    revoked_at: datetime | None
