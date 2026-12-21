import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from watchtower.config import settings
from watchtower.engine.sweeper import sweep_once


async def run_sweeper() -> None:
    engine = create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_pool_max_overflow,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        while True:
            await sweep_once(
                session_factory,
                redis_url=settings.redis_url,
                payload_retention_days=settings.payload_retention_days,
            )
            await asyncio.sleep(settings.sweeper_interval_s)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_sweeper())
