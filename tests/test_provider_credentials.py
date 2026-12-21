import base64

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.db.models import ProviderCredential
from watchtower.main import create_app

ADMIN_TOKEN = "test-admin-token"
MASTER_KEY = base64.b64encode(b"p" * 32).decode()


async def test_provider_credentials_are_encrypted_and_only_last_four_are_returned(
    service_urls,
    migrate_database,
    configured_env,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN, master_key=MASTER_KEY))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tenant = await client.post(
                "/v1/admin/tenants",
                headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
                json={"name": "provider-key-owner"},
            )
            auth = {"Authorization": f"Bearer {tenant.json()['api_key']}"}
            stored = await client.put(
                "/v1/provider-credentials",
                headers=auth,
                json={"provider": "gemini", "api_key": "private-test-provider-key"},
            )
            listed = await client.get("/v1/provider-credentials", headers=auth)
            revoked = await client.delete(
                f"/v1/provider-credentials/{stored.json()['id']}",
                headers=auth,
            )
            after_revoke = await client.get("/v1/provider-credentials", headers=auth)
            async with app.state.session_factory() as session:
                credential = await session.scalar(
                    select(ProviderCredential).where(
                        ProviderCredential.tenant_id == tenant.json()["tenant_id"]
                    )
                )

    assert stored.status_code == 200
    assert stored.json()["key_last4"] == "-key"
    assert "api_key" not in stored.json()
    assert listed.json()[0]["provider"] == "gemini"
    assert revoked.status_code == 204
    assert after_revoke.json() == []
    assert credential is not None
    assert credential.encrypted_secret != b"private-test-provider-key"
    assert b"private-test-provider-key" not in credential.encrypted_secret
