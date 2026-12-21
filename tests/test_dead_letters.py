import base64
from uuid import UUID

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from watchtower.config import Settings
from watchtower.core.secrets import decrypt_secret
from watchtower.db.models import Outbox, Run, WebhookDelivery
from watchtower.engine.advance import advance
from watchtower.main import create_app
from watchtower.providers.fake import FakeProvider

ADMIN_TOKEN = "test-admin-token"


async def test_exhausted_transient_failure_is_visible_and_replay_is_idempotent(
    service_urls,
    migrate_database,
    configured_env,
):
    await migrate_database(service_urls)
    master_key = base64.b64encode(b"d" * 32).decode()
    app = create_app(
        Settings(
            **service_urls,
            admin_token=ADMIN_TOKEN,
            max_model_attempts=1,
            master_key=master_key,
        )
    )
    admin = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
    provider = FakeProvider(failure_at={1: "transient"})
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tenant = await client.post(
                "/v1/admin/tenants",
                headers=admin,
                json={"name": "dead-letter-owner"},
            )
            auth = {"Authorization": f"Bearer {tenant.json()['api_key']}"}
            first_secret = await client.post("/v1/webhook-secret", headers=auth)
            await client.post(
                f"/v1/admin/tenants/{tenant.json()['tenant_id']}/top-ups",
                headers=admin,
                json={"amount_micros": 100_000, "reason": "replay test"},
            )
            submission = await client.post(
                "/v1/runs",
                headers=auth,
                json={
                    "input": "hello",
                    "webhook_url": "https://receiver.example/replay",
                },
            )
            run_id = submission.json()["run_id"]
            await advance(
                UUID(run_id),
                app.state.session_factory,
                {"fake": provider},
                worker_id="dead-letter-worker",
                settings=app.state.settings,
            )

            dead_letters = await client.get("/v1/admin/dead-letters", headers=admin)
            async with app.state.session_factory() as session:
                initial_delivery = await session.scalar(
                    select(WebhookDelivery).where(WebhookDelivery.run_id == UUID(run_id))
                )
            assert initial_delivery is not None
            rotated_secret = await client.post("/v1/webhook-secret", headers=auth)
            replay_headers = {**admin, "Idempotency-Key": "replay-once"}
            replay = await client.post(
                f"/v1/admin/dead-letters/{run_id}/replay",
                headers=replay_headers,
            )
            duplicate = await client.post(
                f"/v1/admin/dead-letters/{run_id}/replay",
                headers=replay_headers,
            )
            advanced = await advance(
                UUID(run_id),
                app.state.session_factory,
                {"fake": provider},
                worker_id="dead-letter-replay-worker",
                settings=app.state.settings,
            )
            async with app.state.session_factory() as session:
                run = await session.get(Run, run_id)
                replay_deliveries = (
                    await session.scalars(
                        select(WebhookDelivery)
                        .where(WebhookDelivery.run_id == UUID(run_id))
                        .order_by(WebhookDelivery.generation)
                    )
                ).all()
                outbox_count = await session.scalar(
                    select(func.count(Outbox.id)).where(
                        Outbox.topic == "advance",
                        Outbox.payload["run_id"].as_string() == run_id,
                    )
                )

    assert dead_letters.status_code == 200
    assert dead_letters.json()[0]["run_id"] == run_id
    assert replay.json()["replayed"] is True
    assert duplicate.json()["replayed"] is False
    assert run is not None
    assert advanced is True
    assert provider.calls == 2
    assert run.status == "succeeded"
    assert run.replay_count == 1
    assert outbox_count == 2
    assert len(replay_deliveries) == 2
    assert replay_deliveries[0].event_id != replay_deliveries[1].event_id
    assert (
        decrypt_secret(replay_deliveries[0].encrypted_secret, master_key)
        == first_secret.json()["secret"]
    )
    assert (
        decrypt_secret(replay_deliveries[1].encrypted_secret, master_key)
        == rotated_secret.json()["secret"]
    )
