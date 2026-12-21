from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession

from watchtower.api.auth import AuthenticatedTenant, require_tenant
from watchtower.api.errors import ApiError
from watchtower.core.idempotency import canonical_request_hash
from watchtower.db.models import Outbox, Run
from watchtower.db.session import get_session

router = APIRouter(prefix="/v1/runs", tags=["runs"])


class RunSubmission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    input: JsonValue | None = None
    messages: list[dict[str, JsonValue]] | None = None
    tools: list[str] = Field(default_factory=list)
    model_policy: dict[str, JsonValue] = Field(default_factory=dict)
    limits: dict[str, int] = Field(default_factory=dict)
    key_source: Literal["platform", "tenant"] = "platform"

    @model_validator(mode="after")
    def require_one_input_form(self) -> "RunSubmission":
        if (self.input is None) == (self.messages is None):
            raise ValueError("Provide exactly one of input or messages")
        if self.messages is not None and not self.messages:
            raise ValueError("messages must contain at least one message")
        if any(limit <= 0 for limit in self.limits.values()):
            raise ValueError("run limits must be positive")
        return self


class RunAccepted(BaseModel):
    run_id: UUID
    status: str


class RunStatus(BaseModel):
    run_id: UUID
    status: str
    result: JsonValue | None
    error: dict[str, JsonValue] | None


@router.post("", response_model=RunAccepted, status_code=status.HTTP_202_ACCEPTED)
async def submit_run(
    body: RunSubmission,
    request: Request,
    tenant: Annotated[AuthenticatedTenant, Depends(require_tenant)],
    session: Annotated[AsyncSession, Depends(get_session)],
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", min_length=1, max_length=255),
    ] = None,
) -> Response:
    key = idempotency_key or str(uuid4())
    request_data = body.model_dump(mode="json", exclude_none=True)
    request_hash = canonical_request_hash(request_data)
    run_id = uuid4()
    input_value: JsonValue = body.input if body.input is not None else body.messages
    config_snapshot: dict[str, object] = {
        "submission_mode": "messages" if body.messages is not None else "input",
        "tools": body.tools,
        "model_policy": body.model_policy,
        "limits": body.limits,
        "key_source": body.key_source,
    }
    max_duration_s = body.limits.get("max_duration_s", 120)

    insert_run = (
        postgres_insert(Run)
        .values(
            id=run_id,
            tenant_id=tenant.id,
            config_snapshot=config_snapshot,
            status="queued",
            idempotency_key=key,
            request_hash=request_hash,
            input=input_value,
            deadline_at=datetime.now(UTC) + timedelta(seconds=max_duration_s),
        )
        .on_conflict_do_nothing(
            index_elements=[Run.tenant_id, Run.idempotency_key],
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
        return Response(
            content=RunAccepted(run_id=inserted_run_id, status="queued").model_dump_json(),
            status_code=status.HTTP_202_ACCEPTED,
            media_type="application/json",
            headers={"Location": f"/v1/runs/{inserted_run_id}"},
        )

    existing_run = await session.scalar(
        select(Run).where(
            Run.tenant_id == tenant.id,
            Run.idempotency_key == key,
        )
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
        headers={"Location": f"/v1/runs/{existing_run.id}"},
    )


@router.get("/{run_id}", response_model=RunStatus)
async def get_run(
    run_id: UUID,
    tenant: Annotated[AuthenticatedTenant, Depends(require_tenant)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RunStatus:
    run = await session.scalar(
        select(Run).where(Run.id == run_id, Run.tenant_id == tenant.id)
    )
    if run is None:
        raise ApiError(404, "not_found", "Run not found")
    return RunStatus(
        run_id=run.id,
        status=run.status,
        result=run.result,
        error=run.error,
    )
