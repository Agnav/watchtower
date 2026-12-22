import asyncio
from uuid import UUID

import pytest
from conftest import create_test_workspace, install_test_human_auth, project_path
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from watchtower.api.middleware import RequestSizeLimitMiddleware
from watchtower.config import Settings
from watchtower.db.models import Project, Run
from watchtower.main import create_app


async def create_tenant(client: AsyncClient, name: str) -> dict[str, str]:
    return await create_test_workspace(client, name)


@pytest.mark.usefixtures("configured_env")
async def test_request_body_limit_rejects_oversized_run_before_parsing(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(
        Settings(
            **service_urls,
            max_request_bytes=1024,
        )
    )
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "request-limit")
            response = await client.post(
                project_path(auth, "/runs"),
                headers=auth,
                json={"input": "x" * 2000},
            )
            assert response.status_code == 413
            assert response.json()["error"]["code"] == "request_too_large"


@pytest.mark.usefixtures("configured_env")
async def test_per_tenant_rate_limit_returns_retry_after_but_allows_idempotent_replay(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(
        Settings(
            **service_urls,
            submission_rate_limit=1,
            submission_rate_window_s=3600,
        )
    )
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "rate-limit")
            first_headers = auth | {"Idempotency-Key": "rate-first"}
            first = await client.post(
                project_path(auth, "/runs"), headers=first_headers, json={"input": "one"}
            )
            assert first.status_code == 202

            replay = await client.post(
                project_path(auth, "/runs"),
                headers=first_headers,
                json={"input": "one"},
            )
            rejected = await client.post(
                project_path(auth, "/runs"),
                headers=auth | {"Idempotency-Key": "rate-second"},
                json={"input": "two"},
            )
            assert replay.status_code == 202
            assert replay.json()["run_id"] == first.json()["run_id"]
            assert rejected.status_code == 429
            assert rejected.headers["retry-after"].isdigit()
            other_auth = await create_tenant(client, "rate-limit-other")
            other_tenant_first = await client.post(
                project_path(other_auth, "/runs"),
                headers=other_auth | {"Idempotency-Key": "other-first"},
                json={"input": "independent bucket"},
            )
            assert other_tenant_first.status_code == 202


@pytest.mark.asyncio
async def test_request_size_limit_counts_chunked_body_without_content_length():
    called = False
    sent = []
    chunks = iter(
        [
            {"type": "http.request", "body": b"123", "more_body": True},
            {"type": "http.request", "body": b"456", "more_body": False},
        ]
    )

    async def app(scope, receive, send):
        nonlocal called
        called = True

    async def receive():
        return next(chunks)

    async def send(message):
        sent.append(message)

    middleware = RequestSizeLimitMiddleware(app, max_bytes=5)
    await middleware(
        {"type": "http", "method": "POST", "path": "/v1/projects/test-project/runs"},
        receive,
        send,
    )
    assert called is False
    assert sent[0]["status"] == 413


@pytest.mark.usefixtures("configured_env")
async def test_active_run_limit_is_atomic_and_replay_does_not_take_another_slot(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "active-limit")
            async with app.state.session_factory() as session:
                await session.execute(
                    update(Project)
                    .where(Project.id == UUID(auth["X-Test-Project-ID"]))
                    .values(max_concurrent_runs=1)
                )
                await session.commit()

            async def submit(key: str, value: str):
                return await client.post(
                    project_path(auth, "/runs"),
                    headers=auth | {"Idempotency-Key": key},
                    json={"input": value},
                )

            first, second = await asyncio.gather(
                submit("active-one", "one"),
                submit("active-two", "two"),
            )
            assert sorted([first.status_code, second.status_code]) == [202, 429]
            accepted = first if first.status_code == 202 else second
            accepted_key = "active-one" if first.status_code == 202 else "active-two"
            replay = await submit(accepted_key, "one" if accepted_key == "active-one" else "two")
            assert replay.status_code == 202
            assert replay.json()["run_id"] == accepted.json()["run_id"]

            async with app.state.session_factory() as session:
                await session.execute(
                    update(Run)
                    .where(Run.id == UUID(accepted.json()["run_id"]))
                    .values(status="succeeded")
                )
                await session.commit()
            after_terminal = await submit("active-after", "three")
            assert after_terminal.status_code == 202


@pytest.mark.usefixtures("configured_env")
async def test_redis_failure_fails_closed_but_does_not_block_existing_replay(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "redis-outage")
            headers = auth | {"Idempotency-Key": "redis-first"}
            first = await client.post(
                project_path(auth, "/runs"), headers=headers, json={"input": "one"}
            )
            assert first.status_code == 202

            class BrokenRedis:
                async def eval(self, *args, **kwargs):
                    raise OSError("redis offline")

                async def aclose(self):
                    return None

            app.state.redis = BrokenRedis()
            replay = await client.post(
                project_path(auth, "/runs"), headers=headers, json={"input": "one"}
            )
            rejected = await client.post(
                project_path(auth, "/runs"),
                headers=auth | {"Idempotency-Key": "redis-second"},
                json={"input": "two"},
            )
            assert replay.status_code == 202
            assert rejected.status_code == 503
