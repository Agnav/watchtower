import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.db.models import Outbox, Run, Step
from watchtower.engine.advance import advance
from watchtower.engine.outbox import publish_pending
from watchtower.engine.sweeper import sweep_once
from watchtower.main import create_app
from watchtower.providers.base import CompletionResponse
from watchtower.providers.fake import FakeCrashProvider, FakeProvider, SimulatedWorkerCrash

ADMIN_TOKEN = "test-admin-token"


async def create_run(client: AsyncClient) -> tuple[UUID, dict[str, str]]:
    tenant_response = await client.post(
        "/v1/admin/tenants",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        json={"name": "engine-tenant"},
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
            response = await client.get(f"/v1/runs/{run_id}", headers=auth)

        assert completed is True
        assert duplicate is False
        assert provider.calls == 1
        assert response.json()["status"] == "succeeded"
        assert response.json()["result"] == "A durable answer"
        async with app.state.session_factory() as session:
            steps = (
                await session.scalars(select(Step).where(Step.run_id == run_id))
            ).all()
            run = await session.get(Run, run_id)
        assert len(steps) == 1
        assert steps[0].status == "completed"
        assert steps[0].step_index == 0
        assert steps[0].attempt == 1
        assert steps[0].response["input_tokens"] == 12
        assert run is not None
        assert run.step_count == 1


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
            steps = (
                await session.scalars(select(Step).where(Step.run_id == run_id))
            ).all()
        assert len(steps) == 1
        assert steps[0].status == "completed"
        assert steps[0].attempt == 2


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
        provider = LeaseExpiringProvider(
            responses=[CompletionResponse(text="Too late")]
        )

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
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(failure_at={1: "transient"})

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, auth = await create_run(client)

        completed = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="failing-worker",
        )

        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            step = await session.scalar(select(Step).where(Step.run_id == run_id))

        assert completed is False
        assert run is not None
        assert run.status == "failed"
        assert step is not None
        assert step.status == "failed"
        assert step.error == {
            "class": "transient",
            "message": "Injected Fake provider failure: transient",
        }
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
                await session.scalars(
                    select(Outbox).where(Outbox.published_at.is_(None))
                )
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
                        Outbox.payload["run_id"].as_string().in_(
                            [str(lost_run_id), str(expired_run_id)]
                        )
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
