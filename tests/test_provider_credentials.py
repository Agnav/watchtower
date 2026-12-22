import base64

from conftest import create_test_workspace, install_test_human_auth
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from watchtower.config import Settings
from watchtower.db.models import ProviderCredential
from watchtower.main import create_app

MASTER_KEY = base64.b64encode(b"p" * 32).decode()


async def test_provider_credentials_are_encrypted_and_only_last_four_are_returned(
    service_urls,
    migrate_database,
    configured_env,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, master_key=MASTER_KEY))
    install_test_human_auth(app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_test_workspace(client, "provider-key-owner")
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
                        ProviderCredential.tenant_id == auth["X-Tenant-ID"]
                    )
                )

    assert stored.status_code == 200
    assert stored.json()["key_last4"] == "-key"
    assert "api_key" not in stored.json()
    assert {item["provider"] for item in listed.json()} == {"fake", "gemini"}
    assert revoked.status_code == 204
    assert {item["provider"] for item in after_revoke.json()} == {"fake"}
    assert credential is not None
    assert credential.encrypted_secret != b"private-test-provider-key"
    assert b"private-test-provider-key" not in credential.encrypted_secret
