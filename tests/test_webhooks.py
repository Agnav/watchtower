import base64
import hashlib
import hmac
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.core.secrets import decrypt_secret
from watchtower.db.models import Outbox, Run, WebhookDelivery
from watchtower.engine.advance import advance
from watchtower.engine.sweeper import sweep_once
from watchtower.main import create_app
from watchtower.providers.fake import FakeProvider
from watchtower.webhooks import deliver_webhook_once

ADMIN_TOKEN = "test-admin-token"
MASTER_KEY = base64.b64encode(b"w" * 32).decode()


@pytest.mark.usefixtures("configured_env")
async def test_run_terminal_transition_creates_signed_webhook_and_retries(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    settings = Settings(
        **service_urls,
        admin_token=ADMIN_TOKEN,
        master_key=MASTER_KEY,
    )
    app = create_app(settings)
    provider = FakeProvider()
    captured: list[tuple[bytes, httpx.Headers]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.content, request.headers))
        return httpx.Response(500 if len(captured) == 1 else 204)

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            admin = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
            tenant_response = await client.post(
                "/v1/admin/tenants",
                headers=admin,
                json={"name": "webhook-tenant"},
            )
            auth = {"Authorization": f"Bearer {tenant_response.json()['api_key']}"}
            first_secret = await client.post("/v1/webhook-secret", headers=auth)
            await client.post(
                f"/v1/admin/tenants/{tenant_response.json()['tenant_id']}/top-ups",
                headers=admin,
                json={"amount_micros": 100_000, "reason": "webhook test"},
            )
            submission = await client.post(
                "/v1/runs",
                headers={
                    **auth,
                    "traceparent": "00-11111111111111111111111111111111-2222222222222222-01",
                },
                json={
                    "input": "hello",
                    "webhook_url": "https://receiver.example/hooks/watchtower",
                },
            )
            run_id = UUID(submission.json()["run_id"])
        completed = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="webhook-test-worker",
            settings=settings,
        )
        async with app.state.session_factory() as session:
            delivery = await session.scalar(
                select(WebhookDelivery).where(WebhookDelivery.run_id == run_id)
            )
            run = await session.get(Run, run_id)
        assert delivery is not None
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            rotated = await client.post("/v1/webhook-secret", headers=auth)
        first = await deliver_webhook_once(
            delivery.id,
            app.state.session_factory,
            settings=settings,
            client_factory=factory,
        )
        async with app.state.session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery.id)
        assert delivery is not None
        async with app.state.session_factory() as session:
            stale_events = (
                await session.scalars(
                    select(Outbox).where(
                        Outbox.topic == "webhook",
                        Outbox.payload["delivery_id"].as_string() == str(delivery.id),
                    )
                )
            ).all()
            for event in stale_events:
                event.published_at = delivery.next_attempt_at
            await session.commit()
        swept = await sweep_once(
            app.state.session_factory,
            now=delivery.next_attempt_at,
        )
        async with app.state.session_factory() as session:
            recovered_event = await session.scalar(
                select(Outbox).where(
                    Outbox.topic == "webhook",
                    Outbox.payload["delivery_id"].as_string() == str(delivery.id),
                    Outbox.published_at.is_(None),
                )
            )
        second = await deliver_webhook_once(
            delivery.id,
            app.state.session_factory,
            settings=settings,
            now=delivery.next_attempt_at,
            client_factory=factory,
        )
        async with app.state.session_factory() as session:
            final_delivery = await session.get(WebhookDelivery, delivery.id)
            webhook_events = (
                await session.scalars(
                    select(Outbox).where(
                        Outbox.topic == "webhook",
                        Outbox.payload["delivery_id"].as_string() == str(delivery.id),
                    )
                )
            ).all()

    assert completed is True
    assert run is not None and run.status == "succeeded"
    assert run.traceparent is not None
    assert run.traceparent.startswith("00-11111111111111111111111111111111-")
    assert first == "retry"
    assert swept.recovered == 0
    assert recovered_event is not None
    assert second == "delivered"
    assert final_delivery is not None and final_delivery.status == "delivered"
    assert final_delivery.attempts == 2
    assert rotated.json()["secret"] != first_secret.json()["secret"]
    assert (
        decrypt_secret(final_delivery.encrypted_secret, MASTER_KEY) == first_secret.json()["secret"]
    )
    assert len(webhook_events) == 3
    assert sum(event.published_at is None for event in webhook_events) == 1
    assert captured[0][0] == captured[1][0] == final_delivery.body
    assert captured[0][1]["x-watchtower-event-id"] == str(final_delivery.event_id)
    assert captured[1][1]["x-watchtower-event-id"] == str(final_delivery.event_id)
    timestamp = captured[1][1]["x-watchtower-timestamp"].encode()
    body = captured[1][0]
    # The delivery snapshot, not the tenant's current secret, signs these bytes.
    secret = decrypt_secret(final_delivery.encrypted_secret, MASTER_KEY).encode()
    expected = hmac.new(secret, timestamp + b"." + body, hashlib.sha256).hexdigest()
    assert captured[1][1]["x-watchtower-signature"] == f"v1={expected}"
