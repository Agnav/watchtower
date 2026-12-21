from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.db.models import Outbox, Run


@dataclass(frozen=True)
class SweepResult:
    recovered: int
    deadline_failed: int


async def sweep_once(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    limit: int = 100,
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

        await session.commit()
    return SweepResult(recovered=recovered, deadline_failed=deadline_failed)
