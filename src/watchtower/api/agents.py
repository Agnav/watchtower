from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import Principal, require_active_project, require_project
from watchtower.api.errors import ApiError
from watchtower.db.models import Agent, AgentVersion, Tool
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/projects/{project_id}/agents", tags=["agents"])


class AgentVersionCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    system_prompt: str = Field(min_length=1, max_length=20000)
    model_policy: dict[str, JsonValue] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list, max_length=64)
    limits: dict[str, int] = Field(default_factory=dict)
    key_source: Literal["tenant"] = "tenant"

    @model_validator(mode="after")
    def validate_config(self) -> "AgentVersionCreate":
        if len(set(self.tools)) != len(self.tools):
            raise ValueError("tools must not contain duplicate names")
        if any(value <= 0 for value in self.limits.values()):
            raise ValueError("run limits must be positive")
        max_output_tokens = self.model_policy.get("max_output_tokens")
        if max_output_tokens is not None and (
            type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 32_768
        ):
            raise ValueError("max_output_tokens must be a whole number from 1 to 32768")
        return self


class AgentVersionResponse(BaseModel):
    agent: str
    version: int
    config: dict[str, object]


class AgentSummary(BaseModel):
    name: str
    latest_version: int


@router.post(
    "/{name}/versions",
    response_model=AgentVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def publish_version(
    project_id: UUID,
    name: str,
    body: AgentVersionCreate,
    tenant: Annotated[Principal, Depends(require_active_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AgentVersionResponse:
    if (
        not name
        or len(name) > 128
        or not name[0].isalpha()
        or not all(char.isalnum() or char in "_-" for char in name)
    ):
        raise ApiError(422, "invalid_agent_name", "Agent name has an invalid format")

    tools = (
        (
            await session.scalars(
                select(Tool).where(Tool.project_id == project_id, Tool.name.in_(body.tools))
            )
        ).all()
        if body.tools
        else []
    )
    by_name = {tool.name: tool for tool in tools}
    missing = set(body.tools) - by_name.keys()
    if missing:
        raise ApiError(
            422,
            "unknown_agent_tool",
            "One or more tools are not registered for this tenant",
        )

    agent_id = uuid4()
    await session.execute(
        postgres_insert(Agent)
        .values(
            id=agent_id,
            tenant_id=tenant.tenant_id,
            project_id=project_id,
            name=name,
            latest_version=0,
        )
        .on_conflict_do_nothing(index_elements=[Agent.project_id, Agent.name])
    )
    agent = await session.scalar(
        select(Agent).where(Agent.project_id == project_id, Agent.name == name).with_for_update()
    )
    if agent is None:
        await session.rollback()
        raise ApiError(500, "agent_publish_failed", "Agent could not be loaded")

    version_number = agent.latest_version + 1
    config: dict[str, object] = {
        "system_prompt": body.system_prompt,
        "model_policy": body.model_policy,
        "limits": body.limits,
        "key_source": body.key_source,
        "tools": body.tools,
        "tool_definitions": [
            {
                "id": str(by_name[tool_name].id),
                "name": tool_name,
                "description": by_name[tool_name].description,
                "url": by_name[tool_name].url,
                "input_schema": by_name[tool_name].input_schema,
                "auth_type": by_name[tool_name].auth_type,
                "credential_ref": str(by_name[tool_name].id)
                if by_name[tool_name].auth_type == "bearer"
                else None,
                "timeout_ms": by_name[tool_name].timeout_ms,
            }
            for tool_name in body.tools
        ],
    }
    version = AgentVersion(
        id=uuid4(),
        agent_id=agent.id,
        version=version_number,
        config=config,
    )
    agent.latest_version = version_number
    session.add(version)
    await session.commit()
    return AgentVersionResponse(agent=name, version=version_number, config=config)


@router.get("", response_model=list[AgentSummary])
async def list_agents(
    project_id: UUID,
    tenant: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[AgentSummary]:
    agents = (
        await session.scalars(
            select(Agent).where(Agent.project_id == project_id).order_by(Agent.name)
        )
    ).all()
    return [AgentSummary(name=agent.name, latest_version=agent.latest_version) for agent in agents]


@router.get("/{name}/versions/{version}", response_model=AgentVersionResponse)
async def get_version(
    project_id: UUID,
    name: str,
    version: int,
    tenant: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AgentVersionResponse:
    result = await session.execute(
        select(Agent.name, AgentVersion.version, AgentVersion.config)
        .join(AgentVersion, AgentVersion.agent_id == Agent.id)
        .where(Agent.project_id == project_id, Agent.name == name, AgentVersion.version == version)
    )
    row = result.one_or_none()
    if row is None:
        raise ApiError(404, "not_found", "Agent version not found")
    return AgentVersionResponse(agent=row.name, version=row.version, config=row.config)


async def resolve_agent_version(
    session: AsyncSession,
    tenant_id: UUID,
    project_id: UUID,
    name: str,
    version_number: int | None,
) -> tuple[AgentVersion, Agent]:
    agent = await session.scalar(
        select(Agent).where(
            Agent.tenant_id == tenant_id, Agent.project_id == project_id, Agent.name == name
        )
    )
    if agent is None:
        raise ApiError(404, "not_found", "Agent not found")
    version = version_number or agent.latest_version
    record = await session.scalar(
        select(AgentVersion).where(
            AgentVersion.agent_id == agent.id,
            AgentVersion.version == version,
        )
    )
    if record is None:
        raise ApiError(404, "not_found", "Agent version not found")
    return record, agent
