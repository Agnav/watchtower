from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest

from watchtower.config import settings
from watchtower.observability.metrics import create_registry

app = FastAPI(title="Watchtower internal metrics", docs_url=None, openapi_url=None)
registry: CollectorRegistry = create_registry(settings.redis_url)


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok"}
