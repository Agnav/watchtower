from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from taskiq import TaskiqEvents
from taskiq_redis import ListQueueBroker

from watchtower.config import settings
from watchtower.engine.advance import advance
from watchtower.providers.registry import build_provider_registry

broker = ListQueueBroker(url=settings.redis_url, queue_name="watchtower")
engine: AsyncEngine | None = None
session_factory: async_sessionmaker | None = None
provider_registry = build_provider_registry(settings)
worker_id = f"worker-{uuid4()}"


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def start_worker(state) -> None:
    global engine, session_factory
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def stop_worker(state) -> None:
    global engine, session_factory
    if engine is not None:
        await engine.dispose()
    engine = None
    session_factory = None


@broker.task
async def advance_task(run_id: str) -> None:
    if session_factory is None:
        raise RuntimeError("Worker database resources have not started")
    await advance(
        UUID(run_id),
        session_factory,
        provider_registry,
        worker_id=worker_id,
    )


async def enqueue_advance(run_id: str, delay_s: float = 0) -> None:
    if delay_s:
        raise NotImplementedError("Delayed jobs are implemented with retry scheduling")
    await advance_task.kiq(run_id)
