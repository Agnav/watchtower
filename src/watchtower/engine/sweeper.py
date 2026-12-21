from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.db.models import Outbox, Run, Step, WebhookDelivery
from watchtower.observability.metrics import increment, set_gauge
from watchtower.webhooks import record_terminal_delivery


@dataclass(frozen=True)
class SweepResult:
    recovered: int
    deadline_failed: int
    payloads_purged: int = 0


async def sweep_once(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    limit: int = 100,
    redis_url: str | None = None,
    payload_retention_days: int = 30,
) -> SweepResult:
    current_time = now or datetime.now(UTC)
    recovered = 0
    deadline_failed = 0
    payloads_purged = 0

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

        retention_cutoff = current_time - timedelta(days=payload_retention_days)
        pending_delivery = exists(
            select(WebhookDelivery.id).where(
                WebhookDelivery.run_id == Run.id,
                WebhookDelivery.status == "pending",
            )
        )
        purgeable_runs = (
            await session.scalars(
                select(Run)
                .where(
                    Run.status.not_in(("queued", "running")),
                    Run.payload_purged_at.is_(None),
                    Run.updated_at <= retention_cutoff,
                    ~pending_delivery,
                    ~(
                        Run.dead_lettered.is_(True)
                        & Run.cancel_requested.is_(False)
                        & (Run.deadline_at > current_time)
                    ),
                )
                .order_by(Run.updated_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for run in purgeable_runs:
            run.input = None
            run.result = None
            run.payload_purged_at = current_time
            await session.execute(
                update(Step).where(Step.run_id == run.id).values(request=None, response=None)
            )
            payloads_purged += 1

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
    return SweepResult(
        recovered=recovered,
        deadline_failed=deadline_failed,
        payloads_purged=payloads_purged,
    )
