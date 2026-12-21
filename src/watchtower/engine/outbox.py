from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.db.models import Outbox, Run

EnqueueAdvance = Callable[[str], Awaitable[None]]
EnqueueWebhook = Callable[[str], Awaitable[None]]


async def publish_pending(
    session_factory: async_sessionmaker[AsyncSession],
    enqueue_advance: EnqueueAdvance,
    *,
    now: datetime | None = None,
    limit: int = 100,
    enqueue_webhook: EnqueueWebhook | None = None,
) -> int:
    current_time = now or datetime.now(UTC)
    published_count = 0
    async with session_factory() as session:
        events = (
            await session.scalars(
                select(Outbox)
                .where(
                    Outbox.topic.in_(("advance", "webhook"))
                    if enqueue_webhook is not None
                    else Outbox.topic == "advance",
                    Outbox.published_at.is_(None),
                    Outbox.available_at <= current_time,
                )
                .order_by(Outbox.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for event in events:
            advance_run_id: str | None = None
            if event.topic == "advance":
                raw_run_id = event.payload.get("run_id")
                if not isinstance(raw_run_id, str):
                    continue
                advance_run_id = raw_run_id
                await enqueue_advance(raw_run_id)
            elif event.topic == "webhook" and enqueue_webhook is not None:
                delivery_id = event.payload.get("delivery_id")
                if not isinstance(delivery_id, str):
                    continue
                await enqueue_webhook(delivery_id)
            else:
                continue
            event.published_at = current_time
            if advance_run_id is not None:
                run = await session.get(Run, UUID(advance_run_id))
                if run is not None:
                    run.last_enqueued_at = current_time
            published_count += 1
        await session.commit()
    return published_count
