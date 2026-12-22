from conftest import create_test_workspace, project_path
from httpx import ASGITransport, AsyncClient

from watchtower.config import Settings
from watchtower.main import create_app


async def test_project_usage_is_scoped_and_does_not_expose_credit_balance(
    service_urls,
    migrate_database,
    configured_env,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner = await create_test_workspace(client, "usage-owner")
            other = await create_test_workspace(client, "usage-other")
            usage = await client.get(
                project_path(owner, "/usage?group_by=model"), headers=owner
            )
            hidden = await client.get(
                project_path(other, "/usage?group_by=model"), headers=other
            )

    assert usage.status_code == 200
    assert usage.json()["items"] == []
    assert "balance_micros" not in usage.json()
    assert hidden.status_code == 200
    assert hidden.json()["items"] == []
