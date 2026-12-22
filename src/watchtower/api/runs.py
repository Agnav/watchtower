import base64
import binascii
import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.agents import resolve_agent_version
from watchtower.api.auth import Principal, require_project, require_run_project
from watchtower.api.errors import ApiError
from watchtower.core.admission import consume_submission_token
from watchtower.core.idempotency import canonical_request_hash
from watchtower.db.models import Agent, AgentVersion, Outbox, Project, Run, Step, Tenant, Tool
from watchtower.db.session import get_session
from watchtower.observability.metrics import increment
from watchtower.observability.tracing import create_run_traceparent
from watchtower.tools.security import ToolDestinationError, validate_tool_url
from watchtower.webhooks import record_terminal_delivery

router = APIRouter(tags=["runs"])


class RunSubmission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    input: JsonValue | None = None
    messages: list[dict[str, JsonValue]] | None = None
    tools: list[str] = Field(default_factory=list)
    model_policy: dict[str, JsonValue] = Field(default_factory=dict)
    limits: dict[str, int] = Field(default_factory=dict)
    key_source: Literal["tenant"] = "tenant"
    webhook_url: str | None = Field(default=None, max_length=2048)
    agent: str | None = Field(default=None, min_length=1, max_length=128)
    agent_version: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def require_one_input_form(self) -> "RunSubmission":
        if (self.input is None) == (self.messages is None):
            raise ValueError("Provide exactly one of input or messages")
        if self.messages is not None and not self.messages:
            raise ValueError("messages must contain at least one message")
        if any(limit <= 0 for limit in self.limits.values()):
            raise ValueError("run limits must be positive")
        max_output_tokens = self.model_policy.get("max_output_tokens")
        if max_output_tokens is not None and (
            type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 32_768
        ):
            raise ValueError("max_output_tokens must be a whole number from 1 to 32768")
        if self.agent is not None and (
            self.messages is not None
            or bool(self.tools)
            or bool(self.model_policy)
            or bool(self.limits)
        ):
            raise ValueError(
                "saved-agent runs cannot override messages, tools, model_policy, or limits"
            )
        if self.agent_version is not None and self.agent is None:
            raise ValueError("agent_version requires agent")
        return self


class RunAccepted(BaseModel):
    run_id: UUID
    status: str


class RunStatus(BaseModel):
    run_id: UUID
    status: str
    result: JsonValue | None
    error: dict[str, JsonValue] | None


class RunListItem(BaseModel):
    run_id: UUID
    status: str
    agent: str | None
    agent_version: int | None
    created_at: datetime


class RunListResponse(BaseModel):
    items: list[RunListItem]
    next_cursor: str | None


class StepInspection(BaseModel):
    step_index: int
    type: str
    status: str
    attempt: int
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None


class RunCancellation(BaseModel):
    run_id: UUID
    status: str
    cancel_requested: bool


def _encode_cursor(created_at: datetime, run_id: UUID) -> str:
    value = json.dumps([created_at.isoformat(), str(run_id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = json.loads(raw)
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError
        created_at = datetime.fromisoformat(value[0])
        if created_at.tzinfo is None:
            raise ValueError
        return created_at, UUID(value[1])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, binascii.Error) as error:
        raise ApiError(422, "invalid_cursor", "Run cursor is invalid") from error


@router.get("/v1/runs", response_model=RunListResponse)
@router.get("/v1/projects/{project_id}/runs", response_model=RunListResponse)
async def list_runs(
    principal: Annotated[Principal, Depends(require_run_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    agent: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> RunListResponse:
    if not 1 <= limit <= 100:
        raise ApiError(422, "invalid_limit", "limit must be between 1 and 100")
    filter_status = status_filter
    if filter_status is not None and filter_status not in {
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
    }:
        raise ApiError(422, "invalid_status", "status filter is not supported")

    statement = (
        select(Run, Agent.name, AgentVersion.version)
        .outerjoin(AgentVersion, Run.agent_version_id == AgentVersion.id)
        .outerjoin(Agent, AgentVersion.agent_id == Agent.id)
        .where(Run.project_id == principal.project_id)
    )
    if filter_status is not None:
        statement = statement.where(Run.status == filter_status)
    if agent is not None:
        statement = statement.where(Agent.name == agent)
    if cursor is not None:
        created_at, run_id = _decode_cursor(cursor)
        statement = statement.where(
            or_(
                Run.created_at < created_at,
                and_(Run.created_at == created_at, Run.id < run_id),
            )
        )
    rows = (
        await session.execute(
            statement.order_by(Run.created_at.desc(), Run.id.desc()).limit(limit + 1)
        )
    ).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        _encode_cursor(page[-1][0].created_at, page[-1][0].id) if has_more and page else None
    )
    return RunListResponse(
        items=[
            RunListItem(
                run_id=run.id,
                status=run.status,
                agent=agent_name,
                agent_version=version,
                created_at=run.created_at,
            )
            for run, agent_name, version in page
        ],
        next_cursor=next_cursor,
    )


@router.get("/v1/projects/{project_id}/runs/{run_id}/steps", response_model=list[StepInspection])
async def list_run_steps(
    project_id: UUID,
    run_id: UUID,
    tenant: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[StepInspection]:
    run = await session.scalar(select(Run.id).where(Run.id == run_id, Run.project_id == project_id))
    if run is None:
        raise ApiError(404, "not_found", "Run not found")
    steps = (
        await session.scalars(select(Step).where(Step.run_id == run_id).order_by(Step.step_index))
    ).all()
    return [
        StepInspection(
            step_index=step.step_index,
            type=step.type,
            status=step.status,
            attempt=step.attempt,
            started_at=step.started_at,
            finished_at=step.finished_at,
            error_code=(
                str(step.error.get("class", step.error.get("code")))
                if step.error and step.error.get("class", step.error.get("code")) is not None
                else None
            ),
            error_message=("Step failed" if step.error is not None else None),
        )
        for step in steps
    ]


@router.post("/v1/projects/{project_id}/runs/{run_id}/cancel", response_model=RunCancellation)
async def cancel_run(
    project_id: UUID,
    run_id: UUID,
    request: Request,
    tenant: Annotated[Principal, Depends(require_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RunCancellation:
    now = datetime.now(UTC)
    run = await session.scalar(
        select(Run).where(Run.id == run_id, Run.project_id == project_id).with_for_update()
    )
    if run is None:
        raise ApiError(404, "not_found", "Run not found")
    if run.status not in {"queued", "running"}:
        return RunCancellation(
            run_id=run.id,
            status=run.status,
            cancel_requested=run.cancel_requested,
        )
    if run.status == "queued" or run.locked_until is None or run.locked_until < now:
        run.status = "cancelled"
        run.cancel_requested = True
        run.locked_by = None
        run.locked_until = None
        await record_terminal_delivery(
            session,
            run,
            now=now,
            redis_url=request.app.state.settings.redis_url,
        )
    else:
        run.cancel_requested = True
    await session.commit()
    return RunCancellation(
        run_id=run.id,
        status=run.status,
        cancel_requested=run.cancel_requested,
    )


@router.post("/v1/runs", response_model=RunAccepted, status_code=status.HTTP_202_ACCEPTED)
@router.post(
    "/v1/projects/{project_id}/runs",
    response_model=RunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def submit_run(
    body: RunSubmission,
    request: Request,
    tenant: Annotated[Principal, Depends(require_run_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", min_length=1, max_length=255),
    ] = None,
) -> Response:
    if tenant.project_id is None:
        raise ApiError(404, "not_found", "Project not found")
    active_project = await session.scalar(
        select(Project.id).where(
            Project.id == tenant.project_id,
            Project.tenant_id == tenant.tenant_id,
            Project.deleted_at.is_(None),
        )
    )
    if active_project is None:
        raise ApiError(404, "not_found", "Project not found")
    key = idempotency_key or str(uuid4())
    request_data = body.model_dump(mode="json", exclude_none=True)
    request_hash = canonical_request_hash(request_data)
    redis = request.app.state.redis
    existing_run = await session.scalar(
        select(Run).where(
            Run.project_id == tenant.project_id,
            Run.idempotency_key == key,
        )
    )
    if existing_run is not None:
        if existing_run.request_hash != request_hash:
            raise ApiError(
                409,
                "idempotency_key_reuse",
                "Idempotency key was used with a different request",
            )
        return Response(
            content=RunAccepted(
                run_id=existing_run.id,
                status=existing_run.status,
            ).model_dump_json(),
            status_code=status.HTTP_202_ACCEPTED,
            media_type="application/json",
            headers={"Location": f"/v1/projects/{tenant.project_id}/runs/{existing_run.id}"},
        )

    app_settings = request.app.state.settings
    if body.webhook_url is not None:
        try:
            validate_tool_url(body.webhook_url, local_demo=app_settings.local_demo)
        except ToolDestinationError as error:
            raise ApiError(422, "invalid_webhook_url", str(error)) from error
        secret_exists = await session.scalar(
            select(Project.id).where(
                Project.id == tenant.project_id,
                Project.tenant_id == tenant.tenant_id,
                Project.webhook_secret_encrypted.is_not(None),
            )
        )
        if secret_exists is None:
            raise ApiError(
                409,
                "webhook_secret_missing",
                "Create a webhook signing secret before submitting a callback URL",
            )

    run_id = uuid4()
    traceparent = create_run_traceparent(
        str(run_id),
        str(tenant.tenant_id),
        {
            key: request.headers[key]
            for key in ("traceparent", "tracestate")
            if key in request.headers
        },
    )
    agent_version: AgentVersion | None = None
    if body.agent is not None:
        agent_version, _ = await resolve_agent_version(
            session,
            tenant.tenant_id,
            tenant.project_id,
            body.agent,
            body.agent_version,
        )
        agent_config = dict(agent_version.config)
        input_value: JsonValue = body.input
        config_snapshot: dict[str, object] = {
            **agent_config,
            "submission_mode": "input",
            "agent": body.agent,
            "agent_version": agent_version.version,
            "tools": agent_config.get("tools", []),
        }
    else:
        input_value = cast(JsonValue, body.input if body.input is not None else body.messages)
        tool_rows = (
            (
                await session.scalars(
                    select(Tool).where(
                        Tool.project_id == tenant.project_id, Tool.name.in_(body.tools)
                    )
                )
            ).all()
            if body.tools
            else []
        )
        definitions = [
            {
                "id": str(tool.id),
                "name": tool.name,
                "description": tool.description,
                "url": tool.url,
                "input_schema": tool.input_schema,
                "auth_type": tool.auth_type,
                "credential_ref": str(tool.id) if tool.auth_type == "bearer" else None,
                "timeout_ms": tool.timeout_ms,
            }
            for tool in tool_rows
        ]
        config_snapshot = {
            "submission_mode": "messages" if body.messages is not None else "input",
            "tools": body.tools,
            "tool_definitions": definitions,
            "model_policy": body.model_policy,
            "limits": body.limits,
            "key_source": body.key_source,
        }
    if body.webhook_url is not None:
        config_snapshot["webhook_url"] = body.webhook_url
    limits = config_snapshot.get("limits", {})
    max_duration_s = limits.get("max_duration_s", 120) if isinstance(limits, dict) else 120
    if not isinstance(max_duration_s, int) or max_duration_s <= 0:
        raise ApiError(422, "invalid_run_limit", "max_duration_s must be a positive integer")

    tenant_row = await session.scalar(
        select(Tenant).where(Tenant.id == tenant.tenant_id).with_for_update()
    )
    if tenant_row is None:
        raise ApiError(401, "unauthorized", "Tenant is no longer available")
    existing_run = await session.scalar(
        select(Run).where(Run.project_id == tenant.project_id, Run.idempotency_key == key)
    )
    if existing_run is not None:
        if existing_run.request_hash != request_hash:
            raise ApiError(
                409,
                "idempotency_key_reuse",
                "Idempotency key was used with a different request",
            )
        return Response(
            content=RunAccepted(
                run_id=existing_run.id,
                status=existing_run.status,
            ).model_dump_json(),
            status_code=status.HTTP_202_ACCEPTED,
            media_type="application/json",
            headers={"Location": f"/v1/projects/{tenant.project_id}/runs/{existing_run.id}"},
        )
    active_count = await session.scalar(
        select(func.count(Run.id)).where(
            Run.project_id == tenant.project_id,
            Run.status.in_(("queued", "running")),
        )
    )
    project_row = await session.scalar(
        select(Project).where(Project.id == tenant.project_id).with_for_update()
    )
    if project_row is None:
        raise ApiError(404, "not_found", "Project not found")
    if active_count is not None and active_count >= project_row.max_concurrent_runs:
        raise ApiError(
            429,
            "active_run_limit",
            "Tenant has reached its active run limit",
            headers={"Retry-After": "1"},
        )

    try:
        retry_after = await consume_submission_token(
            redis,
            tenant.project_id,
            capacity=project_row.submission_rate_limit,
            window_s=project_row.submission_rate_window_s,
        )
    except Exception as error:
        await session.rollback()
        raise ApiError(
            503,
            "admission_unavailable",
            "Submission admission control is unavailable",
        ) from error
    if retry_after is not None:
        raise ApiError(
            429,
            "submission_rate_limited",
            "Tenant submission rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )

    insert_run = (
        postgres_insert(Run)
        .values(
            id=run_id,
            tenant_id=tenant.tenant_id,
            project_id=tenant.project_id,
            agent_version_id=agent_version.id if agent_version is not None else None,
            config_snapshot=config_snapshot,
            status="queued",
            idempotency_key=key,
            request_hash=request_hash,
            input=input_value,
            traceparent=traceparent,
            deadline_at=datetime.now(UTC) + timedelta(seconds=max_duration_s),
        )
        .on_conflict_do_nothing(
            index_elements=[Run.project_id, Run.idempotency_key],
        )
        .returning(Run.id)
    )
    inserted_run_id = await session.scalar(insert_run)
    if inserted_run_id is not None:
        session.add(
            Outbox(
                topic="advance",
                payload={"run_id": str(inserted_run_id)},
                available_at=datetime.now(UTC),
            )
        )
        await session.commit()
        await increment(
            app_settings.redis_url,
            "watchtower_runs_total",
            {"status": "queued"},
        )
        return Response(
            content=RunAccepted(run_id=inserted_run_id, status="queued").model_dump_json(),
            status_code=status.HTTP_202_ACCEPTED,
            media_type="application/json",
            headers={"Location": f"/v1/projects/{tenant.project_id}/runs/{inserted_run_id}"},
        )

    existing_run = await session.scalar(
        select(Run).where(Run.project_id == tenant.project_id, Run.idempotency_key == key)
    )
    if existing_run is None:
        raise ApiError(409, "idempotency_conflict", "Could not resolve the idempotency key")
    if existing_run.request_hash != request_hash:
        raise ApiError(
            409,
            "idempotency_key_reuse",
            "Idempotency key was used with a different request",
        )
    return Response(
        content=RunAccepted(
            run_id=existing_run.id,
            status=existing_run.status,
        ).model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        media_type="application/json",
        headers={"Location": f"/v1/projects/{tenant.project_id}/runs/{existing_run.id}"},
    )


@router.get("/v1/runs/{run_id}", response_model=RunStatus)
@router.get("/v1/projects/{project_id}/runs/{run_id}", response_model=RunStatus)
async def get_run(
    run_id: UUID,
    principal: Annotated[Principal, Depends(require_run_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RunStatus:
    if principal.project_id is None:
        raise ApiError(404, "not_found", "Project not found")
    run = await session.scalar(
        select(Run).where(Run.id == run_id, Run.project_id == principal.project_id)
    )
    if run is None:
        raise ApiError(404, "not_found", "Run not found")
    return RunStatus(
        run_id=run.id,
        status=run.status,
        result=cast(JsonValue | None, run.result),
        error=cast(dict[str, JsonValue] | None, run.error),
    )
