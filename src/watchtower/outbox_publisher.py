import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from watchtower.config import settings
from watchtower.engine.outbox import publish_pending
from watchtower.worker import broker, enqueue_advance, enqueue_webhook


async def run_publisher() -> None:
    engine = create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_pool_max_overflow,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await broker.startup()
    try:
        while True:
            published = await publish_pending(
                session_factory,
                enqueue_advance,
                enqueue_webhook=enqueue_webhook,
            )
            if published == 0:
                await asyncio.sleep(0.25)
    finally:
        await broker.shutdown()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_publisher())
