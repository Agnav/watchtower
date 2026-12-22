from typing import Annotated, Literal, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response, status
from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import Principal, require_active_project, require_project
from watchtower.api.errors import ApiError
from watchtower.config import Settings
from watchtower.core.secrets import SecretConfigurationError, encrypt_secret
from watchtower.db.models import Tool
from watchtower.db.session import get_session
from watchtower.tools.security import ToolDestinationError, validate_tool_url

router = APIRouter(prefix="/v1/projects/{project_id}/tools", tags=["tools"])


class ToolAuth(BaseModel):
    type: Literal["none", "bearer"] = "none"
    secret: str | None = None

    @model_validator(mode="after")
    def validate_secret(self) -> "ToolAuth":
        if self.type == "bearer" and not self.secret:
            raise ValueError("Bearer auth requires a non-empty secret")
        if self.type == "none" and self.secret is not None:
            raise ValueError("No-auth tools must not include a secret")
        return self


class ToolCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z][A-Za-z0-9_-]*$")
    description: str = Field(min_length=1, max_length=2000)
    url: str = Field(min_length=1, max_length=2048)
    input_schema: dict[str, JsonValue]
    auth: ToolAuth = Field(default_factory=ToolAuth)
    timeout_ms: int = Field(default=5000, ge=100, le=30000)


class ToolResponse(BaseModel):
    id: UUID
    name: str
    description: str
    url: str
    input_schema: dict[str, JsonValue]
    auth_type: str
    timeout_ms: int


def _response(tool: Tool) -> ToolResponse:
    return ToolResponse(
        id=tool.id,
        name=tool.name,
        description=tool.description,
        url=tool.url,
        input_schema=cast(dict[str, JsonValue], tool.input_schema),
        auth_type=tool.auth_type,
        timeout_ms=tool.timeout_ms,
    )


@router.post("", response_model=ToolResponse, status_code=status.HTTP_201_CREATED)
async def create_tool(
    project_id: UUID,
    body: ToolCreate,
    request: Request,
    tenant: Annotated[Principal, Depends(require_active_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ToolResponse:
    settings: Settings = request.app.state.settings
    try:
        validate_tool_url(body.url, local_demo=settings.local_demo)
        Draft202012Validator.check_schema(body.input_schema)
    except ToolDestinationError as error:
        raise ApiError(422, "invalid_tool_url", str(error)) from error
    except SchemaError as error:
        raise ApiError(
            422,
            "invalid_tool_schema",
            "Tool input_schema is not valid JSON Schema",
        ) from error

    encrypted_secret = None
    if body.auth.type == "bearer":
        try:
            encrypted_secret = encrypt_secret(body.auth.secret or "", settings.master_key)
        except SecretConfigurationError as error:
            raise ApiError(503, "secret_storage_unavailable", str(error)) from error

    tool_id = uuid4()
    statement = (
        postgres_insert(Tool)
        .values(
            id=tool_id,
            tenant_id=tenant.tenant_id,
            project_id=project_id,
            name=body.name,
            description=body.description,
            url=body.url,
            input_schema=body.input_schema,
            auth_type=body.auth.type,
            auth_secret_encrypted=encrypted_secret,
            timeout_ms=body.timeout_ms,
        )
        .on_conflict_do_nothing(index_elements=[Tool.project_id, Tool.name])
        .returning(Tool.id)
    )
    inserted_id = await session.scalar(statement)
    if inserted_id is None:
        await session.rollback()
        raise ApiError(409, "tool_name_exists", "A tool with this name already exists")
    await session.commit()
    tool = await session.get(Tool, inserted_id)
    if tool is None:
        raise ApiError(500, "tool_create_failed", "Tool registration could not be loaded")
    return _response(tool)


@router.get("", response_model=list[ToolResponse])
async def list_tools(
    project_id: UUID,
    tenant: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ToolResponse]:
    tools = (
        await session.scalars(select(Tool).where(Tool.project_id == project_id).order_by(Tool.name))
    ).all()
    return [_response(tool) for tool in tools]


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tool(
    project_id: UUID,
    name: str,
    tenant: Annotated[Principal, Depends(require_active_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    tool = await session.scalar(
        select(Tool).where(Tool.project_id == project_id, Tool.name == name)
    )
    if tool is None:
        raise ApiError(404, "not_found", "Tool not found")
    await session.delete(tool)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
