from httpx import ASGITransport, AsyncClient

from watchtower.config import Settings
from watchtower.main import create_app

ADMIN_TOKEN = "test-admin-token"


async def test_admin_price_top_up_and_tenant_usage(service_urls, migrate_database, configured_env):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    admin = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post(
                "/v1/admin/tenants",
                headers=admin,
                json={"name": "billing-api"},
            )
            tenant_id = created.json()["tenant_id"]
            auth = {"Authorization": f"Bearer {created.json()['api_key']}"}
            price = await client.put(
                "/v1/admin/model-prices",
                headers=admin,
                json={
                    "provider": "fake",
                    "model": "fake",
                    "input_micros_per_1k": 123,
                    "output_micros_per_1k": 456,
                },
            )
            topup = await client.post(
                f"/v1/admin/tenants/{tenant_id}/top-ups",
                headers=admin,
                json={"amount_micros": 50_000, "reason": "test funding"},
            )
            usage = await client.get("/v1/usage?group_by=model", headers=auth)

    assert price.status_code == 200
    assert topup.json()["balance_micros"] == 50_000
    assert usage.status_code == 200
    assert usage.json()["balance_micros"] == 50_000
    assert usage.json()["items"] == []
