import asyncio
import base64
import hashlib
import hmac
import json
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.core.secrets import decrypt_secret
from watchtower.db.models import Outbox, Run, WebhookDelivery
from watchtower.engine.advance import advance
from watchtower.engine.sweeper import sweep_once
from watchtower.main import create_app
from watchtower.observability.tracing import configure_tracing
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
    configure_tracing(None)
    tracer_provider = trace.get_tracer_provider()
    assert isinstance(tracer_provider, TracerProvider)
    span_exporter = InMemorySpanExporter()
    tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
    provider = FakeProvider()
    captured: list[tuple[bytes, httpx.Headers]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.content, request.headers))
        if request.url.path.endswith("/exhaust"):
            raise httpx.ReadTimeout("receiver timed out", request=request)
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
            rejected_url = await client.post(
                "/v1/runs",
                headers=auth,
                json={"input": "hello", "webhook_url": "http://receiver.example/hook"},
            )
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
        run_spans = [
            span
            for span in span_exporter.get_finished_spans()
            if span.attributes.get("watchtower.run_id") == str(run_id)
        ]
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
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            exhaust_submission = await client.post(
                "/v1/runs",
                headers=auth,
                json={
                    "input": "exhaust retries",
                    "webhook_url": "https://receiver.example/exhaust",
                },
            )
            exhaust_run_id = UUID(exhaust_submission.json()["run_id"])
        await advance(
            exhaust_run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="webhook-exhaust-worker",
            settings=settings,
        )
        async with app.state.session_factory() as session:
            exhausted_delivery = await session.scalar(
                select(WebhookDelivery).where(WebhookDelivery.run_id == exhaust_run_id)
            )
        assert exhausted_delivery is not None
        exhausted_results = []
        for _ in range(8):
            exhausted_results.append(
                await deliver_webhook_once(
                    exhausted_delivery.id,
                    app.state.session_factory,
                    settings=settings,
                    now=exhausted_delivery.next_attempt_at,
                    client_factory=factory,
                )
            )
            async with app.state.session_factory() as session:
                exhausted_delivery = await session.get(WebhookDelivery, exhausted_delivery.id)
            assert exhausted_delivery is not None
            if exhausted_delivery.status != "pending":
                break
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            admin_deliveries = await client.get(
                "/v1/admin/webhook-deliveries",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
            )

    assert completed is True
    assert rejected_url.status_code == 422
    assert rejected_url.json()["error"]["code"] == "invalid_webhook_url"
    assert run is not None and run.status == "succeeded"
    assert run.traceparent is not None
    assert run.traceparent.startswith("00-11111111111111111111111111111111-")
    run_span = next(span for span in run_spans if span.name == "run")
    model_span = next(span for span in run_spans if span.name == "step.model")
    assert model_span.parent is not None
    assert model_span.parent.span_id == run_span.context.span_id
    assert model_span.context.trace_id == run_span.context.trace_id
    assert model_span.attributes["watchtower.attempt"] == 1
    assert "watchtower.provider_cost_micros" in model_span.attributes
    assert "watchtower.billed_micros" in model_span.attributes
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
    success_event = json.loads(final_delivery.body)
    assert success_event["status"] == "succeeded"
    assert success_event["run_id"] == str(run_id)
    assert set(success_event["cost_summary"]) == {
        "provider_cost_micros",
        "markup_micros",
        "fee_micros",
        "billed_micros",
        "budget_exposure_micros",
    }
    assert captured[0][1]["x-watchtower-event-id"] == str(final_delivery.event_id)
    assert captured[1][1]["x-watchtower-event-id"] == str(final_delivery.event_id)
    timestamp = captured[1][1]["x-watchtower-timestamp"].encode()
    body = captured[1][0]
    # The delivery snapshot, not the tenant's current secret, signs these bytes.
    secret = decrypt_secret(final_delivery.encrypted_secret, MASTER_KEY).encode()
    expected = hmac.new(secret, timestamp + b"." + body, hashlib.sha256).hexdigest()
    assert captured[1][1]["x-watchtower-signature"] == f"v1={expected}"
    assert exhausted_results == ["retry"] * 7 + ["failed"]
    assert exhausted_delivery.status == "failed"
    assert exhausted_delivery.attempts == 8
    assert exhausted_delivery.last_error == "Webhook request failed: ReadTimeout"
    assert any(
        row["delivery_id"] == str(exhausted_delivery.id) and row["status"] == "failed"
        for row in admin_deliveries.json()
    )


@pytest.mark.usefixtures("configured_env")
async def test_webhook_delivery_blocks_nonpublic_peer(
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
    request_bytes: list[bytes] = []
    connection_closed = asyncio.Event()

    async def accept_connection(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        request_bytes.append(await reader.read(4096))
        writer.close()
        await writer.wait_closed()
        connection_closed.set()

    server = await asyncio.start_server(accept_connection, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                admin = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
                tenant = await client.post(
                    "/v1/admin/tenants",
                    headers=admin,
                    json={"name": "blocked-webhook-peer"},
                )
                auth = {"Authorization": f"Bearer {tenant.json()['api_key']}"}
                await client.post("/v1/webhook-secret", headers=auth)
                await client.post(
                    f"/v1/admin/tenants/{tenant.json()['tenant_id']}/top-ups",
                    headers=admin,
                    json={"amount_micros": 100_000, "reason": "peer guard test"},
                )
                submission = await client.post(
                    "/v1/runs",
                    headers=auth,
                    json={
                        "input": "hello",
                        "webhook_url": f"https://127.0.0.1:{port}/hook",
                    },
                )
                run_id = UUID(submission.json()["run_id"])
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": FakeProvider()},
                worker_id="webhook-peer-guard-worker",
                settings=settings,
            )
            async with app.state.session_factory() as session:
                delivery = await session.scalar(
                    select(WebhookDelivery).where(WebhookDelivery.run_id == run_id)
                )
            assert delivery is not None
            result = await deliver_webhook_once(
                delivery.id,
                app.state.session_factory,
                settings=settings,
            )
            await asyncio.wait_for(connection_closed.wait(), timeout=2)

    assert result == "retry"
    assert request_bytes == [b""]
