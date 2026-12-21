import asyncio
import os
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

ADMIN_TOKEN = "test-admin-token"


@pytest.fixture(scope="session")
def service_urls():
    with (
        PostgresContainer("postgres:16", driver="asyncpg") as postgres,
        RedisContainer("redis:7") as redis,
    ):
        pg_url = postgres.get_connection_url().replace(
            "postgresql+asyncpg://", "postgresql+asyncpg://"
        )
        redis_url = f"redis://{redis.get_container_host_ip()}:{redis.get_exposed_port(6379)}/0"
        yield {"database_url": pg_url, "redis_url": redis_url}


@pytest.fixture
def configured_env(service_urls, monkeypatch):
    monkeypatch.setenv("WATCHTOWER_DATABASE_URL", service_urls["database_url"])
    monkeypatch.setenv("WATCHTOWER_REDIS_URL", service_urls["redis_url"])


@pytest.fixture
def migrate_database():
    async def migrate(service_urls: dict[str, str]) -> None:
        environment = os.environ | {
            "WATCHTOWER_DATABASE_URL": service_urls["database_url"],
            "WATCHTOWER_REDIS_URL": service_urls["redis_url"],
        }
        process = await asyncio.create_subprocess_exec(
            "uv",
            "run",
            "--no-sync",
            "alembic",
            "upgrade",
            "head",
            env=environment,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        assert process.returncode == 0, (stdout + stderr).decode()
        from watchtower.db.models import ModelPrice

        engine = create_async_engine(service_urls["database_url"])
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            fake_price = await session.get(ModelPrice, UUID(int=0))
            if fake_price is None:
                fake_price = ModelPrice(
                    id=UUID(int=0),
                    provider="fake",
                    model="fake",
                    tier="test",
                    priority=0,
                    input_micros_per_1k=100,
                    output_micros_per_1k=200,
                )
                session.add(fake_price)
            else:
                fake_price.input_micros_per_1k = 100
                fake_price.output_micros_per_1k = 200
                fake_price.enabled = True
            await session.commit()
        await engine.dispose()

    return migrate
