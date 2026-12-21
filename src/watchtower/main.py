from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from watchtower.config import Settings, settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = create_async_engine(app.state.settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(app.state.settings.redis_url, decode_responses=True)
    app.state.engine = engine
    app.state.redis = redis
    try:
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


def create_app(config: Settings = settings) -> FastAPI:
    app = FastAPI(title="Watchtower", version="0.1.0", lifespan=lifespan)
    app.state.settings = config

    @app.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readiness(request: Request):
        engine: AsyncEngine = request.app.state.engine
        redis: Redis = request.app.state.redis
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
            await redis.ping()
        except Exception:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "dependencies": "unavailable"},
            )
        return {"status": "ready"}

    return app


app = create_app()
