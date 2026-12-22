import hashlib
import hmac
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from cryptography.exceptions import InvalidTag
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.config import Settings
from watchtower.core.secrets import decrypt_secret
from watchtower.db.models import ModelAttempt, Outbox, Project, Run, WebhookDelivery
from watchtower.observability.logging import log_event
from watchtower.observability.metrics import increment
from watchtower.tools.executor import make_guarded_transport
from watchtower.tools.security import ToolDestinationError, validate_tool_url

MAX_DELIVERY_ATTEMPTS = 8
DELIVERY_BASE_DELAY_S = 10 * 60
DELIVERY_MAX_DELAY_S = 10 * 60 * 60
DELIVERY_WINDOW = timedelta(hours=24)
WebhookClientFactory = Callable[[], httpx.AsyncClient]


async def record_terminal_delivery(
    session: AsyncSession,
    run: Run,
    *,
    now: datetime,
    redis_url: str | None = None,
) -> WebhookDelivery | None:
    if redis_url is not None:
        await increment(redis_url, "watchtower_runs_total", {"status": run.status})
        if run.dead_lettered:
            await increment(redis_url, "watchtower_dead_letter_runs_total")
    webhook_url = run.config_snapshot.get("webhook_url")
    if not isinstance(webhook_url, str):
        return None
    project = await session.scalar(
        select(Project).where(Project.id == run.project_id, Project.deleted_at.is_(None))
    )
    if project is None or project.webhook_secret_encrypted is None:
        return None
    previous_generation = await session.scalar(
        select(func.max(WebhookDelivery.generation)).where(WebhookDelivery.run_id == run.id)
    )
    generation = (previous_generation or 0) + 1
    cost_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(ModelAttempt.provider_cost_micros), 0),
                func.coalesce(func.sum(ModelAttempt.markup_micros), 0),
                func.coalesce(func.sum(ModelAttempt.fee_micros), 0),
                func.coalesce(func.sum(ModelAttempt.billed_micros), 0),
                func.coalesce(func.sum(ModelAttempt.budget_exposure_micros), 0),
            ).where(ModelAttempt.run_id == run.id)
        )
    ).one()
    event_id = uuid4()
    event = {
        "event_id": str(event_id),
        "run_id": str(run.id),
        "status": run.status,
        "result": run.result,
        "error": run.error,
        "cost_summary": {
            "provider_cost_micros": int(cost_row[0]),
            "markup_micros": int(cost_row[1]),
            "fee_micros": int(cost_row[2]),
            "billed_micros": int(cost_row[3]),
            "budget_exposure_micros": int(cost_row[4]),
        },
        "occurred_at": now.isoformat(),
    }
    delivery = WebhookDelivery(
        id=uuid4(),
        event_id=event_id,
        run_id=run.id,
        generation=generation,
        url=webhook_url,
        body=json.dumps(event, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(),
        encrypted_secret=project.webhook_secret_encrypted,
        status="pending",
        attempts=0,
        next_attempt_at=now,
    )
    session.add(delivery)
    session.add(
        Outbox(
            topic="webhook",
            payload={"delivery_id": str(delivery.id)},
            available_at=now,
        )
    )
    return delivery


def signature_headers(
    secret: str,
    body: bytes,
    *,
    timestamp: int | None = None,
    event_id: UUID | str | None = None,
) -> dict[str, str]:
    timestamp_value = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(
        secret.encode(),
        str(timestamp_value).encode() + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Watchtower-Timestamp": str(timestamp_value),
        "X-Watchtower-Signature": f"v1={digest}",
    }
    if event_id is not None:
        headers["X-Watchtower-Event-Id"] = str(event_id)
    return headers


async def deliver_webhook_once(
    delivery_id: UUID,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings,
    now: datetime | None = None,
    client_factory: WebhookClientFactory | None = None,
) -> str:
    current_time = now or datetime.now(UTC)
    async with session_factory() as session:
        delivery = await session.scalar(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.id == delivery_id,
                WebhookDelivery.status == "pending",
                WebhookDelivery.next_attempt_at <= current_time,
                (WebhookDelivery.locked_until.is_(None))
                | (WebhookDelivery.locked_until <= current_time),
            )
            .with_for_update(skip_locked=True)
        )
        if delivery is None:
            return "skipped"
        if current_time - delivery.created_at >= DELIVERY_WINDOW:
            delivery.status = "failed"
            delivery.last_error = "Webhook delivery retry window expired"
            await session.commit()
            return "failed"
        run = await session.get(Run, delivery.run_id)
        if run is None:
            delivery.status = "failed"
            delivery.last_error = "Run no longer exists"
            await session.commit()
            return "failed"
        project = await session.scalar(select(Project).where(Project.id == run.project_id))
        if project is None or project.deleted_at is not None:
            delivery.status = "failed"
            delivery.last_error = "Project archived"
            await session.commit()
            return "failed"
        run_id_for_log = str(delivery.run_id)
        tenant_id_for_log = str(run.tenant_id)
        trace_id_for_log = (
            run.traceparent.split("-")[1] if run.traceparent else None
        )
        try:
            validate_tool_url(delivery.url, local_demo=settings.local_demo)
            secret = decrypt_secret(delivery.encrypted_secret, settings.master_key)
        except (InvalidTag, ToolDestinationError, ValueError) as error:
            delivery.status = "failed"
            delivery.attempts = MAX_DELIVERY_ATTEMPTS
            delivery.last_error = f"Webhook configuration invalid: {error}"[:256]
            await session.commit()
            return "failed"
        delivery.attempts += 1
        delivery.locked_until = current_time + timedelta(seconds=60)
        attempt = delivery.attempts
        factory = client_factory or (
            lambda: httpx.AsyncClient(
                transport=make_guarded_transport(settings),
                timeout=10,
                follow_redirects=False,
                trust_env=False,
            )
        )
        url = delivery.url
        body = delivery.body
        event_id = delivery.event_id
        delivery_id_for_log = delivery.id
        await session.commit()

    try:
        async with factory() as client:
            response = await client.post(
                url,
                content=body,
                headers=signature_headers(secret, body, event_id=event_id),
            )
        if 200 <= response.status_code < 300:
            outcome = "delivered"
            error_message = None
        else:
            outcome = "retry"
            error_message = f"Webhook returned HTTP {response.status_code}"
    except httpx.HTTPError as error:
        outcome = "retry"
        error_message = f"Webhook request failed: {type(error).__name__}"

    completed_at = datetime.now(UTC)
    async with session_factory() as session:
        delivery = await session.scalar(
            select(WebhookDelivery)
            .where(WebhookDelivery.id == delivery_id_for_log)
            .with_for_update()
        )
        if delivery is None or delivery.status != "pending" or delivery.attempts != attempt:
            return "skipped"
        delivery.locked_until = None
        delivery.last_error = error_message[:256] if error_message else None
        if outcome == "delivered":
            delivery.status = "delivered"
            delivery.delivered_at = completed_at
        elif attempt >= MAX_DELIVERY_ATTEMPTS or (
            completed_at - delivery.created_at >= DELIVERY_WINDOW
        ):
            delivery.status = "failed"
            outcome = "failed"
        else:
            delay_s = min(DELIVERY_MAX_DELAY_S, DELIVERY_BASE_DELAY_S * (2 ** (attempt - 1)))
            delivery.next_attempt_at = completed_at + timedelta(seconds=delay_s)
            session.add(
                Outbox(
                    topic="webhook",
                    payload={"delivery_id": str(delivery.id)},
                    available_at=delivery.next_attempt_at,
                )
            )
        await session.commit()
    log_event(
        "webhook_delivery_attempted",
        delivery_id=str(delivery_id_for_log),
        event_id=str(event_id),
        run_id=run_id_for_log,
        tenant_id=tenant_id_for_log,
        trace_id=trace_id_for_log,
        attempt=attempt,
        status=outcome,
    )
    return outcome
