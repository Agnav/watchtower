import asyncio
import hashlib
import os

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from watchtower.config import Settings
from watchtower.main import create_app

ADMIN_TOKEN = "test-admin-token"


async def migrate_database(service_urls: dict[str, str]) -> None:
    environment = os.environ | {
        "WATCHTOWER_DATABASE_URL": service_urls["database_url"],
        "WATCHTOWER_REDIS_URL": service_urls["redis_url"],
    }
    process = await asyncio.create_subprocess_exec(
        "uv",
        "run",
        "--no-sync",
        "alembic",
        "upgrade",
        "head",
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, (stdout + stderr).decode()


@pytest.mark.usefixtures("configured_env")
async def test_tenant_api_keys_are_hashed_revocable_and_isolated(service_urls):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            no_admin = await client.post("/v1/admin/tenants", json={"name": "alpha"})
            assert no_admin.status_code == 401

            first_tenant_response = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "alpha"},
            )
            second_tenant_response = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "beta"},
            )
            first_tenant = first_tenant_response.json()
            second_tenant = second_tenant_response.json()
            first_key = first_tenant["api_key"]
            second_tenant_key = second_tenant["api_key"]

            assert first_tenant_response.status_code == 201
            assert second_tenant_response.status_code == 201
            assert first_key.startswith("ag_live_")
            assert first_key not in str(first_tenant_response.json().get("key_hash"))

            first_auth = {"Authorization": f"Bearer {first_key}"}
            second_auth = {"Authorization": f"Bearer {second_tenant_key}"}

            unauthenticated = await client.get("/v1/api-keys")
            assert unauthenticated.status_code == 401

            first_keys = await client.get("/v1/api-keys", headers=first_auth)
            second_keys = await client.get("/v1/api-keys", headers=second_auth)
            assert first_keys.status_code == 200
            assert len(first_keys.json()) == 1
            assert second_keys.status_code == 200
            assert len(second_keys.json()) == 1
            assert first_keys.json()[0]["id"] != second_keys.json()[0]["id"]

            additional_key_response = await client.post("/v1/api-keys", headers=first_auth)
            assert additional_key_response.status_code == 201
            additional_key = additional_key_response.json()
            assert additional_key["api_key"].startswith("ag_live_")

            engine = create_async_engine(service_urls["database_url"])
            async with engine.connect() as connection:
                stored_hash = await connection.scalar(
                    text("SELECT key_hash FROM api_keys WHERE id = :id"),
                    {"id": additional_key["id"]},
                )
            await engine.dispose()
            assert stored_hash == hashlib.sha256(additional_key["api_key"].encode()).hexdigest()
            assert stored_hash != additional_key["api_key"]

            cross_tenant_revoke = await client.delete(
                f"/v1/api-keys/{additional_key['id']}", headers=second_auth
            )
            assert cross_tenant_revoke.status_code == 404

            revoke = await client.delete(
                f"/v1/api-keys/{additional_key['id']}", headers=first_auth
            )
            assert revoke.status_code == 204
            revoked_key_auth = await client.get(
                "/v1/api-keys",
                headers={"Authorization": f"Bearer {additional_key['api_key']}"},
            )
            assert revoked_key_auth.status_code == 401
