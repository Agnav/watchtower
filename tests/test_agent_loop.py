import base64
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import watchtower.tools.executor as executor_module
from watchtower.config import Settings
from watchtower.db.models import Run, Step
from watchtower.engine.advance import advance
from watchtower.main import create_app
from watchtower.providers.base import CompletionResponse
from watchtower.providers.fake import FakeProvider, SimulatedWorkerCrash, tool_call
from watchtower.tools.executor import ToolExecutionResult, execute_tool

ADMIN_TOKEN = "test-admin-token"
MASTER_KEY = base64.b64encode(b"m" * 32).decode()


async def create_tenant(client: AsyncClient) -> dict[str, str]:
    created = await client.post(
        "/v1/admin/tenants",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        json={"name": "agent-loop-tenant"},
    )
    await client.post(
        f"/v1/admin/tenants/{created.json()['tenant_id']}/top-ups",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        json={"amount_micros": 1_000_000, "reason": "test run credits"},
    )
    return {"Authorization": f"Bearer {created.json()['api_key']}"}


async def setup_run(client: AsyncClient, tools: list[str]) -> tuple[UUID, dict[str, str]]:
    auth = await create_tenant(client)
    tool = await client.post(
        "/v1/tools",
        headers=auth,
        json={
            "name": "create_ticket",
            "description": "Create a support ticket",
            "url": "https://tools.example.test/tickets",
            "input_schema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["subject", "description"],
                "additionalProperties": False,
            },
        },
    )
    assert tool.status_code == 201
    run = await client.post(
        "/v1/runs",
        headers=auth,
        json={"input": "Please create a support ticket", "tools": tools},
    )
    assert run.status_code == 202
    return UUID(run.json()["run_id"]), auth


def install_ticket_transport(
    monkeypatch,
    calls: list[httpx.Request],
    created_ticket_ids: list[str],
) -> None:
    ticket_by_key: dict[str, dict[str, str]] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        key = request.headers["Idempotency-Key"]
        ticket = ticket_by_key.get(key)
        if ticket is None:
            payload = json.loads(request.content)
            ticket = {"ticket_id": f"ticket-{len(ticket_by_key) + 1}", **payload}
            ticket_by_key[key] = ticket
            created_ticket_ids.append(ticket["ticket_id"])
        return httpx.Response(201, json=ticket)

    monkeypatch.setattr(
        executor_module,
        "make_guarded_transport",
        lambda settings: httpx.MockTransport(handler),
    )


@pytest.mark.usefixtures("configured_env")
async def test_plain_run_finishes_after_one_model_step(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(responses=[CompletionResponse(text="Plain answer")])

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, auth = await setup_run(client, tools=[])

        finished = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="plain-worker",
            settings=app.state.settings,
        )

        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            steps = (await session.scalars(select(Step).where(Step.run_id == run_id))).all()
        assert finished is True
        assert provider.calls == 1
        assert run is not None
        assert run.status == "succeeded"
        assert run.result == "Plain answer"
        assert len(steps) == 1
        assert steps[0].type == "model"


@pytest.mark.usefixtures("configured_env")
async def test_model_tool_loop_processes_calls_in_order(
    service_urls,
    migrate_database,
    monkeypatch,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(
        responses=[
            CompletionResponse(
                text=None,
                tool_calls=[
                    tool_call(
                        "create_ticket",
                        {"subject": "first", "description": "one"},
                        call_id="call-1",
                    ),
                    tool_call(
                        "create_ticket",
                        {"subject": "second", "description": "two"},
                        call_id="call-2",
                    ),
                ],
            ),
            CompletionResponse(text="Both tickets created"),
        ]
    )
    requests: list[httpx.Request] = []
    created_ticket_ids: list[str] = []
    install_ticket_transport(monkeypatch, requests, created_ticket_ids)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await setup_run(client, tools=["create_ticket"])

        outcomes = [
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id=f"loop-worker-{index}",
                settings=app.state.settings,
            )
            for index in range(4)
        ]
        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            steps = (
                await session.scalars(
                    select(Step).where(Step.run_id == run_id).order_by(Step.step_index)
                )
            ).all()

        assert outcomes == [True, True, True, True]
        assert provider.calls == 2
        assert len(created_ticket_ids) == 2
        assert [request.headers["Idempotency-Key"] for request in requests] == [
            f"{run_id}:1",
            f"{run_id}:2",
        ]
        assert [request.content for request in requests] == [
            b'{"subject":"first","description":"one"}',
            b'{"subject":"second","description":"two"}',
        ]
        assert [step.type for step in steps] == ["model", "tool", "tool", "model"]
        assert [step.status for step in steps] == ["completed"] * 4
        assert run is not None
        assert run.status == "succeeded"
        assert run.result == "Both tickets created"
        second_model_request = steps[-1].request
        assert second_model_request["messages"][-2]["tool_call_id"] == "call-1"
        assert second_model_request["messages"][-1]["tool_call_id"] == "call-2"


@pytest.mark.usefixtures("configured_env")
async def test_transient_tool_error_retries_with_the_same_idempotency_key(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(
        responses=[
            CompletionResponse(
                text=None,
                tool_calls=[
                    tool_call(
                        "create_ticket",
                        {"subject": "retry", "description": "same key"},
                        call_id="retry-call",
                    )
                ],
            ),
            CompletionResponse(text="Ticket created"),
        ]
    )
    now = [datetime.now(UTC)]
    tool_keys: list[str] = []

    async def flaky_tool(*args, **kwargs) -> ToolExecutionResult:
        tool_keys.append(f"{kwargs['run_id']}:{kwargs['step_index']}")
        if len(tool_keys) == 1:
            return ToolExecutionResult("temporary failure", True, "transient")
        return ToolExecutionResult("ticket created")

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await setup_run(client, tools=["create_ticket"])
        assert (
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="tool-retry-worker",
                settings=app.state.settings,
                clock=lambda: now[0],
            )
            is True
        )
        assert (
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="tool-retry-worker",
                settings=app.state.settings,
                clock=lambda: now[0],
                tool_executor=flaky_tool,
            )
            is True
        )
        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            tool_step = await session.scalar(
                select(Step).where(Step.run_id == run_id, Step.type == "tool")
            )
        assert run is not None
        assert tool_step is not None
        assert tool_step.status == "retry_wait"
        now[0] = run.next_attempt_at + timedelta(seconds=1)
        assert (
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="tool-retry-worker",
                settings=app.state.settings,
                clock=lambda: now[0],
                tool_executor=flaky_tool,
            )
            is True
        )

    assert tool_keys[0] == tool_keys[1] == f"{run_id}:1"


@pytest.mark.usefixtures("configured_env")
async def test_unpermitted_model_tool_call_is_returned_as_an_error_without_dispatch(
    service_urls,
    migrate_database,
    monkeypatch,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(
        responses=[
            CompletionResponse(
                text=None,
                tool_calls=[
                    tool_call(
                        "create_ticket",
                        {"subject": "not allowed", "description": "do not send"},
                    )
                ],
            ),
            CompletionResponse(text="I could not create the ticket"),
        ]
    )
    requests: list[httpx.Request] = []
    created_ticket_ids: list[str] = []
    install_ticket_transport(monkeypatch, requests, created_ticket_ids)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, _ = await setup_run(client, tools=[])

        for index in range(3):
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id=f"permission-worker-{index}",
                settings=app.state.settings,
            )
        async with app.state.session_factory() as session:
            steps = (
                await session.scalars(
                    select(Step).where(Step.run_id == run_id).order_by(Step.step_index)
                )
            ).all()

        assert requests == []
        assert created_ticket_ids == []
        assert steps[1].response == {
            "content": "Tool 'create_ticket' is not permitted for this run",
            "is_error": True,
        }
        assert steps[2].request["messages"][-1]["content"] == (
            "Tool 'create_ticket' is not permitted for this run"
        )


@pytest.mark.usefixtures("configured_env")
async def test_worker_crash_after_ticket_response_retries_same_idempotency_key(
    service_urls,
    migrate_database,
    monkeypatch,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    provider = FakeProvider(
        responses=[
            CompletionResponse(
                text=None,
                tool_calls=[
                    tool_call(
                        "create_ticket",
                        {"subject": "crash recovery", "description": "recover once"},
                        call_id="call-crash",
                    )
                ],
            ),
            CompletionResponse(text="Ticket created exactly once"),
        ]
    )
    requests: list[httpx.Request] = []
    created_ticket_ids: list[str] = []
    install_ticket_transport(monkeypatch, requests, created_ticket_ids)
    now = [datetime.now(UTC)]

    def clock() -> datetime:
        return now[0]

    async def crash_after_tool_response(*args, **kwargs) -> ToolExecutionResult:
        result = await execute_tool(*args, **kwargs)
        if len(requests) == 1:
            raise SimulatedWorkerCrash
        return result

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            run_id, auth = await setup_run(client, tools=["create_ticket"])

        await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="model-worker",
            settings=app.state.settings,
            clock=clock,
        )
        with pytest.raises(SimulatedWorkerCrash):
            await advance(
                run_id,
                app.state.session_factory,
                {"fake": provider},
                worker_id="crashed-tool-worker",
                settings=app.state.settings,
                clock=clock,
                lease_s=30,
                tool_executor=crash_after_tool_response,
            )

        async with app.state.session_factory() as session:
            stranded_step = await session.scalar(
                select(Step).where(Step.run_id == run_id, Step.step_index == 1)
            )
        assert stranded_step is not None
        assert stranded_step.status == "in_flight"
        assert len(requests) == 1

        now[0] += timedelta(seconds=31)
        resumed = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="replacement-worker",
            settings=app.state.settings,
            clock=clock,
            lease_s=30,
        )
        finished = await advance(
            run_id,
            app.state.session_factory,
            {"fake": provider},
            worker_id="final-model-worker",
            settings=app.state.settings,
            clock=clock,
            lease_s=30,
        )

        async with app.state.session_factory() as session:
            run = await session.get(Run, run_id)
            steps = (
                await session.scalars(
                    select(Step).where(Step.run_id == run_id).order_by(Step.step_index)
                )
            ).all()
        assert resumed is True
        assert finished is True
        assert len(requests) == 2
        assert len(created_ticket_ids) == 1
        assert requests[0].headers["Idempotency-Key"] == requests[1].headers["Idempotency-Key"]
        assert requests[0].headers["Idempotency-Key"] == f"{run_id}:1"
        assert [step.attempt for step in steps] == [1, 2, 1]
        assert [step.status for step in steps] == ["completed"] * 3
        assert run is not None
        assert run.status == "succeeded"
        assert run.result == "Ticket created exactly once"
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as poll_client:
            status_response = await poll_client.get(f"/v1/runs/{run_id}", headers=auth)
        assert status_response.json()["status"] == "succeeded"
