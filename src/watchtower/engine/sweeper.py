from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.db.models import Outbox, Run, WebhookDelivery
from watchtower.observability.metrics import increment, set_gauge
from watchtower.webhooks import record_terminal_delivery


@dataclass(frozen=True)
class SweepResult:
    recovered: int
    deadline_failed: int


async def sweep_once(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    limit: int = 100,
    redis_url: str | None = None,
) -> SweepResult:
    current_time = now or datetime.now(UTC)
    recovered = 0
    deadline_failed = 0

    async with session_factory() as session:
        runs = (
            await session.scalars(
                select(Run)
                .where(
                    Run.status.in_(("queued", "running")),
                    or_(Run.locked_until.is_(None), Run.locked_until < current_time),
                    or_(Run.next_attempt_at.is_(None), Run.next_attempt_at <= current_time),
                )
                .order_by(Run.created_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()

        for run in runs:
            if run.cancel_requested:
                run.status = "cancelled"
                run.locked_by = None
                run.locked_until = None
                await record_terminal_delivery(
                    session,
                    run,
                    now=current_time,
                    redis_url=redis_url,
                )
                continue
            if run.deadline_at <= current_time:
                run.status = "failed"
                run.error = {
                    "code": "deadline_exceeded",
                    "message": "Run exceeded its deadline",
                }
                run.locked_by = None
                run.locked_until = None
                deadline_failed += 1
                await record_terminal_delivery(
                    session,
                    run,
                    now=current_time,
                    redis_url=redis_url,
                )
                continue

            if (
                run.locked_until is None
                and run.last_enqueued_at is not None
                and run.last_enqueued_at > current_time - timedelta(seconds=30)
            ):
                continue

            pending_outbox = await session.scalar(
                select(Outbox.id).where(
                    Outbox.topic == "advance",
                    Outbox.published_at.is_(None),
                    Outbox.payload["run_id"].as_string() == str(run.id),
                )
            )
            if pending_outbox is None:
                session.add(
                    Outbox(
                        topic="advance",
                        payload={"run_id": str(run.id)},
                        available_at=current_time,
                    )
                )
                recovered += 1

        due_deliveries = (
            await session.scalars(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.status == "pending",
                    WebhookDelivery.next_attempt_at <= current_time,
                    or_(
                        WebhookDelivery.locked_until.is_(None),
                        WebhookDelivery.locked_until <= current_time,
                    ),
                )
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for delivery in due_deliveries:
            pending_event = await session.scalar(
                select(Outbox.id).where(
                    Outbox.topic == "webhook",
                    Outbox.published_at.is_(None),
                    Outbox.payload["delivery_id"].as_string() == str(delivery.id),
                )
            )
            if pending_event is None:
                session.add(
                    Outbox(
                        topic="webhook",
                        payload={"delivery_id": str(delivery.id)},
                        available_at=current_time,
                    )
                )

        if redis_url is not None:
            if recovered:
                await increment(
                    redis_url,
                    "watchtower_stuck_runs_recovered_total",
                    value=recovered,
                )
            oldest_outbox = await session.scalar(
                select(func.min(Outbox.created_at)).where(Outbox.published_at.is_(None))
            )
            lag = (
                max(0.0, (current_time - oldest_outbox).total_seconds())
                if oldest_outbox is not None
                else 0.0
            )
            await set_gauge(redis_url, "watchtower_outbox_lag_seconds", lag)

        await session.commit()
    return SweepResult(recovered=recovered, deadline_failed=deadline_failed)
