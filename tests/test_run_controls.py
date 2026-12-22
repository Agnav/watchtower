import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from conftest import create_test_workspace, install_test_human_auth, project_path
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from watchtower.config import Settings
from watchtower.db.models import Run, Step, WebhookDelivery
from watchtower.engine.advance import advance
from watchtower.engine.sweeper import sweep_once
from watchtower.main import create_app
from watchtower.providers.base import CompletionRequest, CompletionResponse, ToolCall
from watchtower.providers.fake import FakeProvider


class PausingProvider:
    name = "pausing"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()

    async def complete(
        self,
        request: CompletionRequest,
        *,
        api_key: str | None = None,
    ) -> CompletionResponse:
        self.started.set()
        await self.finish.wait()
        return CompletionResponse(text="finished after cancel request")


async def create_tenant(client: AsyncClient, name: str) -> dict[str, str]:
    return await create_test_workspace(client, name)


@pytest.mark.usefixtures("configured_env")
async def test_cancel_and_deadline_transitions_create_webhook_deliveries(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    master_key = base64.b64encode(b"c" * 32).decode()
    app = create_app(Settings(**service_urls, master_key=master_key))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "terminal-webhooks")
            await client.post(project_path(auth, "/webhook-secret"), headers=auth)
            cancelled = await client.post(
                project_path(auth, "/runs"),
                headers=auth,
                json={"input": "cancel me", "webhook_url": "https://receiver.example/cancel"},
            )
            expired = await client.post(
                project_path(auth, "/runs"),
                headers=auth,
                json={"input": "expire me", "webhook_url": "https://receiver.example/expire"},
            )
            limited = await client.post(
                project_path(auth, "/runs"),
                headers=auth,
                json={
                    "input": "limit me",
                    "webhook_url": "https://receiver.example/limit",
                },
            )
            cancel_id = UUID(cancelled.json()["run_id"])
            expired_id = UUID(expired.json()["run_id"])
            limited_id = UUID(limited.json()["run_id"])
            cancel_result = await client.post(
                project_path(auth, f"/runs/{cancel_id}/cancel"), headers=auth
            )

        now = datetime.now(UTC)
        async with app.state.session_factory() as session:
            expired_run = await session.get(Run, expired_id)
            limited_run = await session.get(Run, limited_id)
            assert expired_run is not None
            assert limited_run is not None
            expired_run.status = "running"
            expired_run.locked_until = now - timedelta(seconds=1)
            expired_run.deadline_at = now - timedelta(seconds=1)
            limited_run.config_snapshot = {
                **limited_run.config_snapshot,
                "limits": {"max_steps": 0},
            }
            await session.commit()
        sweep_result = await sweep_once(app.state.session_factory, now=now)
        limited_result = await advance(
            limited_id,
            app.state.session_factory,
            {"fake": FakeProvider()},
            worker_id="step-limit-worker",
            settings=app.state.settings,
        )
        async with app.state.session_factory() as session:
            deliveries = (
                await session.scalars(
                    select(WebhookDelivery).where(
                        WebhookDelivery.run_id.in_((cancel_id, expired_id, limited_id))
                    )
                )
            ).all()
        events = {json.loads(delivery.body)["status"] for delivery in deliveries}
        by_url = {delivery.url: json.loads(delivery.body) for delivery in deliveries}

    assert cancel_result.json()["status"] == "cancelled"
    assert sweep_result.deadline_failed >= 1
    assert limited_result is False
    assert len(deliveries) == 3
    assert events == {"cancelled", "failed"}
    assert by_url["https://receiver.example/expire"]["error"]["code"] == "deadline_exceeded"
    assert by_url["https://receiver.example/limit"]["error"]["code"] == "max_steps_exceeded"


@pytest.mark.usefixtures("configured_env")
async def test_cancel_queued_run_is_terminal_and_worker_does_not_execute(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "cancel-queued")
            submitted = await client.post(
                project_path(auth, "/runs"), headers=auth, json={"input": "hello"}
            )
            run_id = UUID(submitted.json()["run_id"])
            cancelled = await client.post(
                project_path(auth, f"/runs/{run_id}/cancel"), headers=auth
            )
            repeated = await client.post(project_path(auth, f"/runs/{run_id}/cancel"), headers=auth)
            assert cancelled.json()["status"] == "cancelled"
            assert repeated.json()["status"] == "cancelled"

            provider = FakeProvider()
            executed = await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="cancel-worker",
                settings=app.state.settings,
            )
            assert executed is False
            assert provider.calls == 0


@pytest.mark.usefixtures("configured_env")
async def test_running_cancel_is_observed_after_current_provider_call(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "cancel-active")
            submitted = await client.post(
                project_path(auth, "/runs"), headers=auth, json={"input": "hello"}
            )
            run_id = UUID(submitted.json()["run_id"])

            provider = PausingProvider()
            task = asyncio.create_task(
                advance(
                    run_id,
                    app.state.session_factory,
                    {"fake": provider},
                    worker_id="active-worker",
                    settings=app.state.settings,
                )
            )
            await provider.started.wait()
            requested = await client.post(
                project_path(auth, f"/runs/{run_id}/cancel"), headers=auth
            )
            assert requested.json()["status"] == "running"
            assert requested.json()["cancel_requested"] is True
            provider.finish.set()
            await task

            state = await client.get(project_path(auth, f"/runs/{run_id}"), headers=auth)
            assert state.json()["status"] == "cancelled"
            async with app.state.session_factory() as session:
                step = await session.scalar(select(Step).where(Step.run_id == run_id))
            assert step is not None
            assert step.status == "completed"


@pytest.mark.usefixtures("configured_env")
async def test_worker_enforces_step_limit_before_dispatching_next_step(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "step-limit")
            submitted = await client.post(
                project_path(auth, "/runs"),
                headers=auth,
                json={"input": "hello", "limits": {"max_steps": 1}},
            )
            run_id = UUID(submitted.json()["run_id"])
            provider = FakeProvider(
                responses=[
                    CompletionResponse(
                        text=None,
                        tool_calls=[
                            ToolCall(
                                id="call-1",
                                name="lookup",
                                arguments={"id": "x"},
                            )
                        ],
                    )
                ]
            )
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="limit-worker",
                settings=app.state.settings,
            )
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="limit-worker",
                settings=app.state.settings,
            )
            result = await client.get(project_path(auth, f"/runs/{run_id}"), headers=auth)
            assert result.json()["status"] == "failed"
            assert result.json()["error"]["code"] == "max_steps_exceeded"
            assert provider.calls == 1


@pytest.mark.usefixtures("configured_env")
async def test_worker_checks_deadline_before_provider_dispatch(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "deadline-guard")
            submitted = await client.post(
                project_path(auth, "/runs"), headers=auth, json={"input": "hello"}
            )
            run_id = UUID(submitted.json()["run_id"])
            async with app.state.session_factory() as session:
                await session.execute(
                    update(Run)
                    .where(Run.id == run_id)
                    .values(deadline_at=datetime.now(UTC) - timedelta(seconds=1))
                )
                await session.commit()
            provider = FakeProvider()
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="deadline-worker",
                settings=app.state.settings,
            )
            result = await client.get(project_path(auth, f"/runs/{run_id}"), headers=auth)
            assert result.json()["status"] == "failed"
            assert result.json()["error"]["code"] == "deadline_exceeded"
            assert provider.calls == 0


@pytest.mark.usefixtures("configured_env")
async def test_sweeper_cancels_cancel_requested_run_after_lease_expires(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "cancel-recovery")
            submitted = await client.post(
                project_path(auth, "/runs"), headers=auth, json={"input": "hello"}
            )
            run_id = UUID(submitted.json()["run_id"])
            now = datetime.now(UTC)
            async with app.state.session_factory() as session:
                await session.execute(
                    update(Run)
                    .where(Run.id == run_id)
                    .values(
                        status="running",
                        locked_by="lost-worker",
                        locked_until=now - timedelta(seconds=1),
                        cancel_requested=True,
                    )
                )
                await session.commit()
            swept = await sweep_once(app.state.session_factory, now=now)
            assert swept.recovered == 0
            result = await client.get(project_path(auth, f"/runs/{run_id}"), headers=auth)
            assert result.json()["status"] == "cancelled"


@pytest.mark.usefixtures("configured_env")
async def test_sweeper_does_not_finalize_deadline_while_call_lease_is_active(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "active-deadline")
            submitted = await client.post(
                project_path(auth, "/runs"), headers=auth, json={"input": "hello"}
            )
            run_id = UUID(submitted.json()["run_id"])
            now = datetime.now(UTC)
            async with app.state.session_factory() as session:
                await session.execute(
                    update(Run)
                    .where(Run.id == run_id)
                    .values(
                        status="running",
                        locked_by="active-worker",
                        locked_until=now + timedelta(seconds=30),
                        deadline_at=now - timedelta(seconds=1),
                    )
                )
                await session.commit()
            swept = await sweep_once(app.state.session_factory, now=now)
            assert swept.deadline_failed == 0
            result = await client.get(project_path(auth, f"/runs/{run_id}"), headers=auth)
            assert result.json()["status"] == "running"
