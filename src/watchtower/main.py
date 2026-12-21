from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from watchtower.api.agents import router as agents_router
from watchtower.api.billing import router as billing_router
from watchtower.api.dead_letters import router as dead_letters_router
from watchtower.api.errors import ApiError, api_error_handler, validation_error_handler
from watchtower.api.keys import router as api_keys_router
from watchtower.api.middleware import RequestSizeLimitMiddleware
from watchtower.api.provider_credentials import router as provider_credentials_router
from watchtower.api.runs import router as runs_router
from watchtower.api.tenants import router as tenants_router
from watchtower.api.tools import router as tools_router
from watchtower.api.webhook_deliveries import router as webhook_deliveries_router
from watchtower.api.webhook_secrets import router as webhook_secrets_router
from watchtower.config import Settings, settings
from watchtower.observability.tracing import configure_tracing


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    configure_tracing(app.state.settings.otel_exporter_otlp_endpoint)
    engine = create_async_engine(
        app.state.settings.database_url,
        pool_pre_ping=True,
        pool_size=app.state.settings.database_pool_size,
        max_overflow=app.state.settings.database_pool_max_overflow,
    )
    redis = Redis.from_url(
        app.state.settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    app.state.engine = engine
    app.state.redis = redis
    app.state.session_factory = session_factory
    try:
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


def create_app(config: Settings = settings) -> FastAPI:
    app = FastAPI(title="Watchtower", version="0.1.0", lifespan=lifespan)
    app.state.settings = config
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=config.max_request_bytes)
    app.add_exception_handler(ApiError, cast(Any, api_error_handler))
    app.add_exception_handler(RequestValidationError, cast(Any, validation_error_handler))
    app.include_router(tenants_router)
    app.include_router(billing_router)
    app.include_router(dead_letters_router)
    app.include_router(provider_credentials_router)
    app.include_router(webhook_secrets_router)
    app.include_router(webhook_deliveries_router)
    app.include_router(agents_router)
    app.include_router(api_keys_router)
    app.include_router(runs_router)
    app.include_router(tools_router)

    @app.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readiness(request: Request):
        engine: AsyncEngine = request.app.state.engine
        redis: Redis = request.app.state.redis
        try:
            async with engine.connect() as connection:
                await connection.execute(select(1))
            await redis.ping()
        except Exception:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "dependencies": "unavailable"},
            )
        return {"status": "ready"}

    return app


app = create_app()
