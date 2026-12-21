import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.db.models import (
    LedgerEntry,
    ModelAttempt,
    Outbox,
    Run,
    Step,
    Tenant,
    WebhookDelivery,
)
from watchtower.engine.advance import advance
from watchtower.engine.billing import settle_attempt
from watchtower.engine.outbox import publish_pending
from watchtower.engine.sweeper import sweep_once
from watchtower.main import create_app
from watchtower.observability.tracing import configure_tracing
from watchtower.providers.base import CompletionResponse
from watchtower.providers.fake import FakeCrashProvider, FakeProvider, SimulatedWorkerCrash

ADMIN_TOKEN = "test-admin-token"


async def create_run(client: AsyncClient) -> tuple[UUID, dict[str, str]]:
    tenant_response = await client.post(
        "/v1/admin/tenants",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        json={"name": "engine-tenant"},
    )
    await client.post(
        f"/v1/admin/tenants/{tenant_response.json()['tenant_id']}/top-ups",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        json={"amount_micros": 1_000_000, "reason": "test run credits"},
    )
    api_key = tenant_response.json()["api_key"]
    auth = {"Authorization": f"Bearer {api_key}"}
    run_response = await client.post("/v1/runs", headers=auth, json={"input": "hello"})
    assert run_response.status_code == 202
    return UUID(run_response.json()["run_id"]), auth


@pytest.mark.usefixtures("configured_env")
async def test_advance_persists_a_fake_model_step_and_ignores_duplicate_job(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(
        responses=[CompletionResponse(text="A durable answer", input_tokens=12, output_tokens=4)]
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, auth = await create_run(client)

            completed = await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="test-worker",
            )
            duplicate = await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="duplicate-worker",
            )
            await client.put(
                "/v1/admin/model-prices",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={
                    "provider": "fake",
                    "model": "fake",
                    "input_micros_per_1k": 999,
                    "output_micros_per_1k": 999,
                },
            )
            response = await client.get(f"/v1/runs/{run_id}", headers=auth)
            usage = await client.get("/v1/usage?group_by=model", headers=auth)

        assert completed is True
        assert duplicate is False
        assert provider.calls == 1
        assert response.json()["status"] == "succeeded"
        assert response.json()["result"] == "A durable answer"
        assert usage.json()["items"][0]["period"] == "fake"
        assert usage.json()["items"][0]["provider_cost_micros"] == 3
        async with app.state.session_factory() as session:
            steps = (await session.scalars(select(Step).where(Step.run_id == run_id))).all()
            run = await session.get(Run, run_id)
            attempt = await session.scalar(
                select(ModelAttempt).where(ModelAttempt.run_id == run_id)
            )
            entries = (
                await session.scalars(select(LedgerEntry).where(LedgerEntry.run_id == run_id))
            ).all()
            tenant = await session.get(Tenant, run.tenant_id if run else None)
            if attempt is not None:
                model_step = next(step for step in steps if step.type == "model")
                assert model_step.started_at is not None
                assert model_step.finished_at is not None
                assert attempt.finished_at is not None
                assert model_step.started_at <= attempt.started_at
                assert attempt.finished_at <= model_step.finished_at
                await settle_attempt(
                    session,
                    attempt=attempt,
                    input_tokens=12,
                    output_tokens=4,
                    usage_known=True,
                    successful=True,
                    finished_at=datetime.now(UTC),
                )
                await session.commit()
                replayed_entries = (
                    await session.scalars(select(LedgerEntry).where(LedgerEntry.run_id == run_id))
                ).all()
            else:
                replayed_entries = []
        assert len(steps) == 1
        assert steps[0].status == "completed"
        assert steps[0].step_index == 0
        assert steps[0].attempt == 1
        assert steps[0].response["input_tokens"] == 12
        assert run is not None
        assert run.step_count == 1
        assert attempt is not None
        assert attempt.usage_known is True
        assert attempt.provider_cost_micros is not None
        assert attempt.input_micros_per_1k == 100
        assert attempt.output_micros_per_1k == 200
        assert {entry.kind for entry in entries} == {"reserve", "release", "settle"}
        assert len(replayed_entries) == len(entries)
        assert sum(entry.amount_micros for entry in entries) == -attempt.billed_micros
        assert tenant is not None


@pytest.mark.usefixtures("configured_env")
async def test_run_budget_blocks_dispatch_and_records_no_credit_debit(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider()
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tenant_response = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "budget-limited"},
            )
            tenant_id = tenant_response.json()["tenant_id"]
            auth = {"Authorization": f"Bearer {tenant_response.json()['api_key']}"}
            await client.post(
                f"/v1/admin/tenants/{tenant_id}/top-ups",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"amount_micros": 100_000, "reason": "budget test"},
            )
            submitted = await client.post(
                "/v1/runs",
                headers=auth,
                json={"input": "hello", "limits": {"max_cost_micros": 1}},
            )
            run_id = UUID(submitted.json()["run_id"])
            finished = await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="budget-worker",
            )
            state = await client.get(f"/v1/runs/{run_id}", headers=auth)
        assert finished is False
        assert provider.calls == 0
        assert state.json()["error"]["code"] == "budget_exceeded"


@pytest.mark.usefixtures("configured_env")
async def test_concurrent_model_reservations_atomically_enforce_monthly_budget(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(latency_s=0.01)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tenant_response = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "concurrent-budget"},
            )
            tenant_id = tenant_response.json()["tenant_id"]
            auth = {"Authorization": f"Bearer {tenant_response.json()['api_key']}"}
            admin = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
            await client.put(
                "/v1/admin/model-prices",
                headers=admin,
                json={
                    "provider": "fake",
                    "model": "fake",
                    "input_micros_per_1k": 100,
                    "output_micros_per_1k": 200,
                },
            )
            await client.post(
                f"/v1/admin/tenants/{tenant_id}/top-ups",
                headers=admin,
                json={"amount_micros": 100_000, "reason": "concurrency test"},
            )
            await client.put(
                f"/v1/admin/tenants/{tenant_id}/budget",
                headers=admin,
                json={"monthly_budget_micros": 2_000},
            )
            run_ids = []
            for _ in range(2):
                submission = await client.post(
                    "/v1/runs",
                    headers=auth,
                    json={"input": "hello"},
                )
                run_ids.append(UUID(submission.json()["run_id"]))

            outcomes = await asyncio.gather(
                *(
                    advance(
                        run_id,
                        app.state.session_factory,
                        {"fake": provider},
                        worker_id=f"budget-worker-{index}",
                    )
                    for index, run_id in enumerate(run_ids)
                )
            )
            states = [await client.get(f"/v1/runs/{run_id}", headers=auth) for run_id in run_ids]

        assert provider.calls == 1, (
            outcomes,
            [response.json() for response in states],
        )
        assert sum(outcomes) == 1
        assert {response.json()["status"] for response in states} == {"succeeded", "failed"}
        failed = next(
            response.json() for response in states if response.json()["status"] == "failed"
        )
        assert failed["error"]["code"] == "budget_exceeded"


@pytest.mark.usefixtures("configured_env")
async def test_transient_provider_failure_schedules_persisted_retry(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    now = [datetime.now(UTC)]
    provider = FakeProvider(failure_at={1: "transient"})
    retry_settings = Settings(**service_urls, admin_token=ADMIN_TOKEN)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, auth = await create_run(client)
        first = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="retry-worker",
            clock=lambda: now[0],
            settings=retry_settings,
        )
        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            step = await session.scalar(select(Step).where(Step.run_id == run_id))
        assert first is False
        assert run is not None
        assert run.status == "queued"
        assert run.dead_lettered is False
        assert run.next_attempt_at is not None
        assert step is not None
        assert step.status == "retry_wait"

        now[0] = run.next_attempt_at + timedelta(seconds=1)
        retried = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="retry-worker",
            clock=lambda: now[0],
            settings=retry_settings,
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            state = await client.get(f"/v1/runs/{run_id}", headers=auth)

    assert retried is True
    assert provider.calls == 2
    assert state.json()["status"] == "succeeded"


@pytest.mark.usefixtures("configured_env")
async def test_permanent_provider_failure_does_not_schedule_retry(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(failure_at={1: "permanent"})
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await create_run(client)
        completed = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="permanent-error-worker",
            settings=app.state.settings,
        )
        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)

    assert completed is False
    assert provider.calls == 1
    assert run is not None
    assert run.status == "failed"
    assert run.next_attempt_at is None
    assert run.dead_lettered is False
    assert run.error is not None
    assert run.error["code"] == "permanent"


@pytest.mark.usefixtures("configured_env")
@pytest.mark.parametrize(
    "model_policy",
    [
        {"mode": "tier", "tier": "cheap"},
        {"mode": "auto", "auto_cheap_max_input_tokens": 2_000},
    ],
)
async def test_tier_routing_selects_configured_model_price(
    service_urls,
    migrate_database,
    model_policy,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider()
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            admin = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
            tenant = await client.post(
                "/v1/admin/tenants",
                headers=admin,
                json={"name": "tier-routing"},
            )
            auth = {"Authorization": f"Bearer {tenant.json()['api_key']}"}
            await client.post(
                f"/v1/admin/tenants/{tenant.json()['tenant_id']}/top-ups",
                headers=admin,
                json={"amount_micros": 100_000, "reason": "tier routing test"},
            )
            price = await client.put(
                "/v1/admin/model-prices",
                headers=admin,
                json={
                    "provider": "fake",
                    "model": "fake-cheap",
                    "tier": "cheap",
                    "priority": 0,
                    "input_micros_per_1k": 100,
                    "output_micros_per_1k": 200,
                },
            )
            submission = await client.post(
                "/v1/runs",
                headers=auth,
                json={
                    "input": "hello",
                    "model_policy": model_policy,
                },
            )
            run_id = UUID(submission.json()["run_id"])
        assert price.status_code == 200
        completed = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="tier-routing-worker",
            settings=app.state.settings,
        )
        async with app.state.session_factory() as session:
            attempt = await session.scalar(
                select(ModelAttempt).where(ModelAttempt.run_id == run_id)
            )

    assert completed is True
    assert attempt is not None
    assert attempt.provider == "fake"
    assert attempt.model == "fake-cheap"


@pytest.mark.usefixtures("configured_env")
async def test_fallback_chain_moves_to_next_model_after_primary_retries(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    configure_tracing(None)
    tracer_provider = trace.get_tracer_provider()
    assert isinstance(tracer_provider, TracerProvider)
    span_exporter = InMemorySpanExporter()
    tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(failure_at={1: "transient", 2: "transient"})
    now = [datetime.now(UTC)]
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            admin = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
            tenant = await client.post(
                "/v1/admin/tenants",
                headers=admin,
                json={"name": "fallback-routing"},
            )
            auth = {"Authorization": f"Bearer {tenant.json()['api_key']}"}
            await client.post(
                f"/v1/admin/tenants/{tenant.json()['tenant_id']}/top-ups",
                headers=admin,
                json={"amount_micros": 100_000, "reason": "fallback routing test"},
            )
            await client.put(
                "/v1/admin/model-prices",
                headers=admin,
                json={
                    "provider": "fake",
                    "model": "fake-fallback",
                    "input_micros_per_1k": 100,
                    "output_micros_per_1k": 200,
                },
            )
            submission = await client.post(
                "/v1/runs",
                headers=auth,
                json={
                    "input": "hello",
                    "model_policy": {
                        "mode": "fallback_chain",
                        "models": [
                            {"provider": "fake", "model": "fake"},
                            {"provider": "fake", "model": "fake-fallback"},
                        ],
                        "primary_attempts": 2,
                    },
                },
            )
            run_id = UUID(submission.json()["run_id"])
        for index in range(3):
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id=f"fallback-worker-{index}",
                settings=app.state.settings,
                clock=lambda: now[0],
            )
            async with app.state.session_factory() as session:
                run = await session.get(Run, run_id)
                attempts = (
                    await session.scalars(
                        select(ModelAttempt)
                        .where(ModelAttempt.run_id == run_id)
                        .order_by(ModelAttempt.attempt)
                    )
                ).all()
            if run is not None and run.next_attempt_at is not None:
                now[0] = run.next_attempt_at + timedelta(seconds=1)

    assert provider.calls == 3
    assert [attempt.model for attempt in attempts] == ["fake", "fake", "fake-fallback"]
    assert run is not None
    assert run.status == "succeeded"
    fallback_spans = [
        span
        for span in span_exporter.get_finished_spans()
        if span.attributes.get("watchtower.run_id") == str(run_id) and span.name == "step.model"
    ]
    fallback_span = next(
        span for span in fallback_spans if "watchtower.fallback_from_model" in span.attributes
    )
    assert fallback_span.attributes["watchtower.fallback_from_model"] == "fake"
    assert fallback_span.attributes["watchtower.attempt"] == 3


@pytest.mark.usefixtures("configured_env")
async def test_expired_in_flight_step_is_retried_without_duplicate_step(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    now = datetime(2026, 1, 1, tzinfo=UTC)
    simulated_clock = [now]

    def clock() -> datetime:
        return simulated_clock[0]

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await create_run(client)

        crashing_provider = FakeCrashProvider(
            crash_on_call=1,
            responses=[CompletionResponse(text="Recovered result")],
        )
        with pytest.raises(SimulatedWorkerCrash):
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": crashing_provider},
                worker_id="crashing-worker",
                clock=clock,
                lease_s=30,
            )

        async with app.state.session_factory() as session:
            step_before_recovery = await session.scalar(
                select(Step).where(Step.run_id == run_id, Step.step_index == 0)
            )
        assert step_before_recovery is not None
        assert step_before_recovery.status == "in_flight"
        assert step_before_recovery.attempt == 1

        simulated_clock[0] += timedelta(seconds=31)
        provider = FakeProvider(responses=[CompletionResponse(text="Recovered result")])
        recovered = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="recovery-worker",
            clock=clock,
            lease_s=30,
        )

        assert recovered is True
        assert provider.calls == 1
        async with app.state.session_factory() as session:
            steps = (await session.scalars(select(Step).where(Step.run_id == run_id))).all()
            attempts = (
                await session.scalars(
                    select(ModelAttempt)
                    .where(ModelAttempt.run_id == run_id)
                    .order_by(ModelAttempt.attempt)
                )
            ).all()
        assert len(steps) == 1
        assert steps[0].status == "completed"
        assert steps[0].attempt == 2
        assert len(attempts) == 2
        assert attempts[0].usage_known is False
        assert attempts[0].budget_exposure_micros > 0
        assert attempts[1].usage_known is True


@pytest.mark.usefixtures("configured_env")
async def test_worker_that_loses_lease_cannot_persist_provider_result(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    now = [datetime(2026, 1, 1, tzinfo=UTC)]

    class LeaseExpiringProvider(FakeProvider):
        async def complete(self, request):
            now[0] += timedelta(seconds=61)
            return await super().complete(request)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await create_run(client)
        provider = LeaseExpiringProvider(responses=[CompletionResponse(text="Too late")])

        completed = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="expired-worker",
            clock=lambda: now[0],
            lease_s=60,
        )

        assert completed is False
        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            step = await session.scalar(select(Step).where(Step.run_id == run_id))
        assert run is not None
        assert run.status == "running"
        assert run.result is None
        assert step is not None
        assert step.status == "in_flight"


@pytest.mark.usefixtures("configured_env")
async def test_fake_provider_error_is_persisted_as_a_failed_step(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN, max_model_attempts=1))
    provider = FakeProvider(failure_at={1: "transient"})

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, auth = await create_run(client)

        completed = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="failing-worker",
            settings=app.state.settings,
        )

        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            step = await session.scalar(select(Step).where(Step.run_id == run_id))
            attempt = await session.scalar(
                select(ModelAttempt).where(ModelAttempt.run_id == run_id)
            )
            entries = (
                await session.scalars(select(LedgerEntry).where(LedgerEntry.run_id == run_id))
            ).all()
            tenant = await session.get(Tenant, run.tenant_id if run else None)

        assert completed is False
        assert run is not None
        assert run.status == "failed"
        assert step is not None
        assert step.status == "failed"
        assert step.error == {
            "class": "transient",
            "message": "Injected Fake provider failure: transient",
        }
        assert attempt is not None
        assert attempt.usage_known is False
        assert attempt.budget_exposure_micros > 0
        assert {entry.kind for entry in entries} == {"reserve", "release"}
        assert sum(entry.amount_micros for entry in entries) == 0
        assert tenant is not None
        assert tenant.balance_micros == 1_000_000
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            result = await client.get(f"/v1/runs/{run_id}", headers=auth)
        assert result.json()["status"] == "failed"


@pytest.mark.usefixtures("configured_env")
async def test_outbox_publisher_enqueues_then_marks_event_published(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    queued_run_ids: list[str] = []

    async def enqueue(run_id: str) -> None:
        queued_run_ids.append(run_id)

    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as session:
            stale_events = (
                await session.scalars(select(Outbox).where(Outbox.published_at.is_(None)))
            ).all()
            for event in stale_events:
                event.published_at = datetime.now(UTC)
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await create_run(client)

        published_count = await publish_pending(app.state.session_factory, enqueue)
        second_publish_count = await publish_pending(app.state.session_factory, enqueue)

        assert published_count == 1
        assert second_publish_count == 0
        assert queued_run_ids == [str(run_id)]


@pytest.mark.usefixtures("configured_env")
async def test_cancelled_worker_releases_its_lease(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider_started = asyncio.Event()

    class BlockingProvider(FakeProvider):
        async def complete(self, request):
            provider_started.set()
            await asyncio.Event().wait()
            return CompletionResponse(text="unreachable")

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await create_run(client)
        task = asyncio.create_task(
            advance(
                run_id,
                app.state.session_factory,
                {"fake": BlockingProvider()},
                worker_id="shutdown-worker",
            )
        )
        await provider_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            step = await session.scalar(select(Step).where(Step.run_id == run_id))
        assert run is not None
        assert run.status == "queued"
        assert run.locked_by is None
        assert run.locked_until is None
        assert step is not None
        assert step.status == "in_flight"


@pytest.mark.usefixtures("configured_env")
async def test_sweeper_recovers_lost_jobs_and_fails_expired_runs(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    now = datetime.now(UTC)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            lost_run_id, _ = await create_run(client)
            expired_run_id, _ = await create_run(client)

        async with app.state.session_factory() as session:
            lost_run = await session.get(Run, lost_run_id)
            expired_run = await session.get(Run, expired_run_id)
            assert lost_run is not None
            assert expired_run is not None
            lost_run.last_enqueued_at = now - timedelta(seconds=31)
            expired_run.status = "running"
            expired_run.locked_by = "old-worker:old-claim"
            expired_run.locked_until = now - timedelta(seconds=1)
            expired_run.deadline_at = now - timedelta(seconds=1)
            for event in (
                await session.scalars(
                    select(Outbox).where(
                        Outbox.payload["run_id"]
                        .as_string()
                        .in_([str(lost_run_id), str(expired_run_id)])
                    )
                )
            ).all():
                event.published_at = now - timedelta(seconds=31)
            await session.commit()

        swept = await sweep_once(app.state.session_factory, now=now)
        duplicate_sweep = await sweep_once(app.state.session_factory, now=now)

        assert swept.recovered >= 1
        assert swept.deadline_failed == 1
        assert duplicate_sweep.recovered == 0
        async with app.state.session_factory() as session:
            expired_run = await session.get(Run, expired_run_id)
            pending_event = await session.scalar(
                select(Outbox).where(
                    Outbox.payload["run_id"].as_string() == str(lost_run_id),
                    Outbox.published_at.is_(None),
                )
            )
        assert expired_run is not None
        assert expired_run.status == "failed"
        assert expired_run.locked_by is None
        assert expired_run.error["code"] == "deadline_exceeded"
        assert pending_event is not None


@pytest.mark.usefixtures("configured_env")
async def test_sweeper_purges_only_expired_terminal_payloads(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    now = datetime.now(UTC)
    old = now - timedelta(days=31)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            purge_id, _ = await create_run(client)
            replay_id, _ = await create_run(client)
            delivery_id, _ = await create_run(client)
            expired_dead_letter_id, _ = await create_run(client)
            active_id, _ = await create_run(client)

        async with app.state.session_factory() as session:
            purge_run = await session.get(Run, purge_id)
            replay_run = await session.get(Run, replay_id)
            delivery_run = await session.get(Run, delivery_id)
            expired_dead_letter = await session.get(Run, expired_dead_letter_id)
            active_run = await session.get(Run, active_id)
            assert purge_run is not None
            assert replay_run is not None
            assert delivery_run is not None
            assert expired_dead_letter is not None
            assert active_run is not None
            purge_run.status = "succeeded"
            purge_run.result = {"answer": "private"}
            purge_run.updated_at = old
            session.add(
                Step(
                    run_id=purge_id,
                    step_index=0,
                    type="model",
                    status="completed",
                    request={"prompt": "private"},
                    response={"text": "private"},
                )
            )
            replay_run.status = "failed"
            replay_run.dead_lettered = True
            replay_run.deadline_at = now + timedelta(days=1)
            replay_run.updated_at = old
            expired_dead_letter.status = "failed"
            expired_dead_letter.dead_lettered = True
            expired_dead_letter.deadline_at = now - timedelta(seconds=1)
            expired_dead_letter.result = {"answer": "expired replay payload"}
            expired_dead_letter.updated_at = old
            active_run.status = "running"
            active_run.updated_at = old
            delivery_run.status = "succeeded"
            delivery_run.result = {"answer": "retain until delivery"}
            delivery_run.updated_at = old
            delivery_run.config_snapshot = {
                **delivery_run.config_snapshot,
                "webhook_url": "https://receiver.example/hook",
            }
            session.add(
                WebhookDelivery(
                    event_id=uuid4(),
                    run_id=delivery_id,
                    generation=1,
                    url="https://receiver.example/hook",
                    body=b'{"result":"retain"}',
                    encrypted_secret=b"test",
                    status="pending",
                    attempts=0,
                    next_attempt_at=now,
                )
            )
            await session.commit()

        swept = await sweep_once(
            app.state.session_factory,
            now=now,
            payload_retention_days=30,
        )
        repeated = await sweep_once(
            app.state.session_factory,
            now=now,
            payload_retention_days=30,
        )

        async with app.state.session_factory() as session:
            purged = await session.get(Run, purge_id)
            purged_step = await session.scalar(select(Step).where(Step.run_id == purge_id))
            replay = await session.get(Run, replay_id)
            delivery_run = await session.get(Run, delivery_id)
            expired_dead_letter = await session.get(Run, expired_dead_letter_id)
            active_run = await session.get(Run, active_id)

        assert swept.payloads_purged == 2
        assert repeated.payloads_purged == 0
        assert purged is not None
        assert purged.input is None
        assert purged.result is None
        assert purged.payload_purged_at == now
        assert purged_step is not None
        assert purged_step.request is None
        assert purged_step.response is None
        assert replay is not None and replay.input is not None
        assert replay.dead_lettered is True
        assert expired_dead_letter is not None
        assert expired_dead_letter.result is None
        assert expired_dead_letter.payload_purged_at == now
        assert active_run is not None and active_run.input is not None
        assert delivery_run is not None
        assert delivery_run.result == {"answer": "retain until delivery"}
