import asyncio
import os

import pytest
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

ADMIN_TOKEN = "test-admin-token"


@pytest.fixture(scope="session")
def service_urls():
    with (
        PostgresContainer("postgres:16", driver="asyncpg") as postgres,
        RedisContainer("redis:7") as redis,
    ):
        pg_url = postgres.get_connection_url().replace("postgresql+asyncpg://", "postgresql+asyncpg://")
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

    return migrate
