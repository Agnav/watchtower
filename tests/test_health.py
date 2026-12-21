import asyncio
import os

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from watchtower.config import Settings
from watchtower.main import create_app


@pytest.mark.usefixtures("configured_env")
async def test_health_and_readiness_with_postgres_and_redis(service_urls):
    app = create_app(Settings(**service_urls))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            health = await client.get("/healthz")
            ready = await client.get("/readyz")

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}


async def test_readiness_fails_if_database_is_unavailable():
    app = create_app(
        Settings(
            database_url="postgresql+asyncpg://bad:bad@127.0.0.1:1/bad",
            redis_url="redis://127.0.0.1:1/0",
        )
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/readyz")
    assert response.status_code == 503


async def test_alembic_migrates_an_empty_database(service_urls):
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
    engine = create_async_engine(service_urls["database_url"])
    async with engine.connect() as connection:
        tenants_exists = await connection.scalar(
            text("SELECT to_regclass('public.tenants') IS NOT NULL")
        )
        api_keys_exists = await connection.scalar(
            text("SELECT to_regclass('public.api_keys') IS NOT NULL")
        )
    await engine.dispose()
    assert tenants_exists
    assert api_keys_exists
