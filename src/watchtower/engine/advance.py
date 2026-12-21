import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from watchtower.config import Settings
from watchtower.db.models import Run
from watchtower.providers.base import Provider
from watchtower.tools.executor import ToolExecutionResult

Clock = Callable[[], datetime]
ProviderRegistry = Mapping[str, Provider]
ToolExecutor = Callable[..., Awaitable[ToolExecutionResult]]


def utc_now() -> datetime:
    return datetime.now(UTC)


def normalize_messages(run: Run) -> list[dict[str, object]]:
    return normalize_input(run.input, str(run.config_snapshot.get("submission_mode", "input")))


def normalize_input(input_value: object, submission_mode: str) -> list[dict[str, object]]:
    if submission_mode == "messages":
        if not isinstance(input_value, list):
            raise ValueError("Stored message input must be a list")
        return [dict(message) for message in input_value if isinstance(message, dict)]
    if isinstance(input_value, str):
        content: object = input_value
    else:
        content = json.dumps(input_value, ensure_ascii=False, sort_keys=True)
    return [{"role": "user", "content": content}]


async def advance(
    run_id: UUID,
    session_factory: async_sessionmaker[AsyncSession],
    providers: ProviderRegistry,
    *,
    worker_id: str,
    clock: Clock = utc_now,
    lease_s: float = 60,
    settings: Settings | None = None,
    tool_executor: ToolExecutor | None = None,
) -> bool:
    from watchtower.engine.runner import advance_one_step

    return await advance_one_step(
        run_id,
        session_factory,
        providers,
        worker_id=worker_id,
        clock=clock,
        lease_s=lease_s,
        settings=settings,
        tool_executor=tool_executor,
    )
