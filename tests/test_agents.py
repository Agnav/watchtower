import base64
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.db.models import AgentVersion, Run
from watchtower.main import create_app

ADMIN_TOKEN = "test-admin-token"
MASTER_KEY = base64.b64encode(b"m" * 32).decode()


async def create_tenant(client: AsyncClient, name: str) -> dict[str, str]:
    response = await client.post(
        "/v1/admin/tenants",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        json={"name": name},
    )
    return {"Authorization": f"Bearer {response.json()['api_key']}"}


@pytest.mark.usefixtures("configured_env")
async def test_agent_versions_are_immutable_and_runs_keep_resolved_snapshot(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(
        Settings(**service_urls, admin_token=ADMIN_TOKEN, master_key=MASTER_KEY)
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "saved-agent-owner")
            tool = await client.post(
                "/v1/tools",
                headers=auth,
                json={
                    "name": "lookup_order",
                    "description": "Lookup order",
                    "url": "https://tools.example.test/orders",
                    "input_schema": {"type": "object"},
                    "auth": {"type": "bearer", "secret": "tool-secret"},
                },
            )
            assert tool.status_code == 201

            first = await client.post(
                "/v1/agents/support/versions",
                headers=auth,
                json={
                    "system_prompt": "Use the first prompt",
                    "tools": ["lookup_order"],
                    "limits": {"max_steps": 4},
                },
            )
            assert first.status_code == 201
            first_version = first.json()
            assert "tool-secret" not in first.text
            definition = first_version["config"]["tool_definitions"][0]
            assert definition["credential_ref"]
            assert "secret" not in definition

            accepted = await client.post(
                "/v1/runs",
                headers=auth | {"Idempotency-Key": "saved-run-1"},
                json={"agent": "support", "input": "Where is my order?"},
            )
            assert accepted.status_code == 202
            run_id = UUID(accepted.json()["run_id"])

            second = await client.post(
                "/v1/agents/support/versions",
                headers=auth,
                json={
                    "system_prompt": "Use the second prompt",
                    "tools": ["lookup_order"],
                    "limits": {"max_steps": 8},
                },
            )
            assert second.status_code == 201
            assert second.json()["version"] == 2

            replay = await client.post(
                "/v1/runs",
                headers=auth | {"Idempotency-Key": "saved-run-1"},
                json={"agent": "support", "input": "Where is my order?"},
            )
            assert replay.status_code == 202
            assert replay.json()["run_id"] == str(run_id)

            listed = await client.get("/v1/agents", headers=auth)
            assert listed.json() == [{"name": "support", "latest_version": 2}]
            old = await client.get("/v1/agents/support/versions/1", headers=auth)
            assert old.json() == first_version

            async with app.state.session_factory() as session:
                run = await session.scalar(select(Run).where(Run.id == run_id))
            assert run is not None
            async with app.state.session_factory() as session:
                version = await session.get(AgentVersion, run.agent_version_id)
            assert run.config_snapshot["system_prompt"] == "Use the first prompt"
            assert run.config_snapshot["limits"] == {"max_steps": 4}
            assert version is not None
            assert version.version == 1


@pytest.mark.usefixtures("configured_env")
async def test_agent_tools_are_tenant_scoped_and_saved_runs_reject_overrides(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_tenant(client, "agent-owner")
            other_auth = await create_tenant(client, "agent-reader")
            publish = await client.post(
                "/v1/agents/private/versions",
                headers=auth,
                json={"system_prompt": "private"},
            )
            assert publish.status_code == 201
            hidden = await client.get("/v1/agents/private/versions/1", headers=other_auth)
            assert hidden.status_code == 404
            override = await client.post(
                "/v1/runs",
                headers=auth,
                json={
                    "agent": "private",
                    "input": "hello",
                    "model_policy": {"model": "fake"},
                },
            )
            assert override.status_code == 422
