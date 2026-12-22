import hashlib
from datetime import UTC, datetime

import pytest
from conftest import create_test_workspace, project_path
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.db.models import ApiKey
from watchtower.main import create_app


@pytest.mark.usefixtures("configured_env")
async def test_project_api_keys_are_hashed_revocable_and_isolated(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first_auth = await create_test_workspace(client, "alpha")
            second_auth = await create_test_workspace(client, "beta")
            unauthenticated = await client.get(project_path(first_auth, "/runs"))
            assert unauthenticated.status_code == 401

            first_runs = await client.get(project_path(first_auth, "/runs"), headers=first_auth)
            second_runs = await client.get(project_path(second_auth, "/runs"), headers=second_auth)
            cross_project = await client.get(
                project_path(second_auth, "/runs"), headers=first_auth
            )
            assert first_runs.status_code == 200
            assert second_runs.status_code == 200
            assert cross_project.status_code == 404

            async with app.state.session_factory() as session:
                key = await session.scalar(
                    select(ApiKey).where(
                        ApiKey.project_id == first_auth["X-Test-Project-ID"]
                    )
                )
                assert key is not None
                raw_token = first_auth["Authorization"].removeprefix("Bearer ")
                assert key.key_hash == hashlib.sha256(raw_token.encode()).hexdigest()
                assert key.key_hash != raw_token
                key.revoked_at = datetime.now(UTC)
                await session.commit()

            revoked = await client.get(project_path(first_auth, "/runs"), headers=first_auth)
            assert revoked.status_code == 401
            assert revoked.json()["error"]["code"] == "unauthorized"
