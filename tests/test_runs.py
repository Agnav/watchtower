import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from watchtower.config import Settings
from watchtower.db.models import Outbox, Run
from watchtower.main import create_app

ADMIN_TOKEN = "test-admin-token"


@pytest.mark.usefixtures("configured_env")
async def test_submit_poll_and_idempotency_are_tenant_scoped(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "runs-tenant"},
            )
            other_tenant_response = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "other-runs-tenant"},
            )
            api_key = created.json()["api_key"]
            auth = {"Authorization": f"Bearer {api_key}"}
            other_auth = {
                "Authorization": f"Bearer {other_tenant_response.json()['api_key']}"
            }
            payload = {"input": "summarize this", "tools": []}

            first = await client.post(
                "/v1/runs",
                headers={**auth, "Idempotency-Key": "same-request"},
                json=payload,
            )
            repeat = await client.post(
                "/v1/runs",
                headers={**auth, "Idempotency-Key": "same-request"},
                json=payload,
            )
            conflict = await client.post(
                "/v1/runs",
                headers={**auth, "Idempotency-Key": "same-request"},
                json={"input": "different request"},
            )
            polling = await client.get(
                f"/v1/runs/{first.json()['run_id']}",
                headers=auth,
            )
            cross_tenant_poll = await client.get(
                f"/v1/runs/{first.json()['run_id']}",
                headers=other_auth,
            )
            invalid_submission = await client.post(
                "/v1/runs",
                headers=auth,
                json={"input": "ambiguous", "messages": [{"role": "user", "content": "x"}]},
            )

            assert first.status_code == 202
            assert repeat.status_code == 202
            assert first.json()["run_id"] == repeat.json()["run_id"]
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "idempotency_key_reuse"
            assert polling.status_code == 200
            assert polling.json() == {
                "run_id": first.json()["run_id"],
                "status": "queued",
                "result": None,
                "error": None,
            }
            assert cross_tenant_poll.status_code == 404
            assert invalid_submission.status_code == 422
            assert invalid_submission.json()["error"]["code"] == "validation_error"

            async with app.state.session_factory() as session:
                run_count = await session.scalar(
                    select(func.count())
                    .select_from(Run)
                    .where(Run.tenant_id == created.json()["tenant_id"])
                )
                event_count = await session.scalar(
                    select(func.count())
                    .select_from(Outbox)
                    .where(
                        Outbox.topic == "advance",
                        Outbox.payload["run_id"].as_string() == first.json()["run_id"],
                    )
                )
            assert run_count == 1
            assert event_count == 1


@pytest.mark.usefixtures("configured_env")
async def test_concurrent_idempotent_submissions_create_one_run(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "concurrent-tenant"},
            )
            auth = {"Authorization": f"Bearer {created.json()['api_key']}"}
            headers = {**auth, "Idempotency-Key": "concurrent-key"}
            payload = {"messages": [{"role": "user", "content": "hello"}]}

            responses = await asyncio.gather(
                *(
                    client.post("/v1/runs", headers=headers, json=payload)
                    for _ in range(8)
                )
            )

            assert all(response.status_code == 202 for response in responses)
            assert len({response.json()["run_id"] for response in responses}) == 1
            async with app.state.session_factory() as session:
                run_count = await session.scalar(
                    select(func.count())
                    .select_from(Run)
                    .where(Run.tenant_id == created.json()["tenant_id"])
                )
                event_count = await session.scalar(
                    select(func.count())
                    .select_from(Outbox)
                    .where(
                        Outbox.payload["run_id"].as_string()
                        == responses[0].json()["run_id"]
                    )
                )
            assert run_count == 1
            assert event_count == 1
