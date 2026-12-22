from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from watchtower.config import Settings
from watchtower.db.models import Run, Step
from watchtower.main import create_app
from conftest import create_test_workspace, project_path


@pytest.mark.usefixtures("configured_env")
async def test_run_listing_has_stable_cursor_and_tenant_scoped_filters(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_test_workspace(client, "run-list-owner")
            other_auth = await create_test_workspace(client, "run-list-other")
            run_ids = []
            for index in range(3):
                response = await client.post(
                    project_path(auth, "/runs"),
                    headers=auth | {"Idempotency-Key": f"list-run-{index}"},
                    json={"input": f"request-{index}"},
                )
                assert response.status_code == 202
                run_ids.append(UUID(response.json()["run_id"]))

            same_time = datetime(2026, 12, 22, tzinfo=UTC)
            async with app.state.session_factory() as session:
                await session.execute(
                    update(Run).where(Run.id.in_(run_ids)).values(created_at=same_time)
                )
                await session.commit()

            page_one = await client.get(
                project_path(auth, "/runs?limit=1&status=queued"), headers=auth
            )
            assert page_one.status_code == 200
            assert len(page_one.json()["items"]) == 1
            cursor = page_one.json()["next_cursor"]
            assert cursor
            page_two = await client.get(
                project_path(auth, "/runs"),
                params={"limit": 1, "status": "queued", "cursor": cursor},
                headers=auth,
            )
            assert page_two.status_code == 200
            assert page_one.json()["items"][0]["run_id"] != page_two.json()["items"][0]["run_id"]
            assert page_two.json()["next_cursor"]

            other_page = await client.get(project_path(other_auth, "/runs"), headers=other_auth)
            assert other_page.json()["items"] == []
            invalid_cursor = await client.get(
                project_path(auth, "/runs?cursor=bad"), headers=auth
            )
            assert invalid_cursor.status_code == 422
            invalid_status = await client.get(
                project_path(auth, "/runs?status=unknown"), headers=auth
            )
            assert invalid_status.status_code == 422


@pytest.mark.usefixtures("configured_env")
async def test_step_inspection_is_ordered_and_does_not_return_payloads(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await create_test_workspace(client, "step-list-owner")
            other_auth = await create_test_workspace(client, "step-list-other")
            accepted = await client.post(
                project_path(auth, "/runs"),
                headers=auth,
                json={"input": "inspect me"},
            )
            run_id = UUID(accepted.json()["run_id"])
            async with app.state.session_factory() as session:
                session.add_all(
                    [
                        Step(
                            id=uuid4(),
                            run_id=run_id,
                            step_index=1,
                            type="tool",
                            status="failed",
                            attempt=2,
                            request={"Authorization": "do-not-return"},
                            response={"content": "do-not-return-this-either"},
                            error={"class": "tool_error", "message": "sensitive detail"},
                        ),
                        Step(
                            id=uuid4(),
                            run_id=run_id,
                            step_index=0,
                            type="model",
                            status="completed",
                            attempt=1,
                            request={"prompt": "private prompt"},
                        ),
                    ]
                )
                await session.commit()

            inspected = await client.get(
                project_path(auth, f"/runs/{run_id}/steps"), headers=auth
            )
            assert inspected.status_code == 200
            assert [step["step_index"] for step in inspected.json()] == [0, 1]
            assert inspected.json()[1]["attempt"] == 2
            assert inspected.json()[1]["error_code"] == "tool_error"
            assert inspected.json()[1]["error_message"] == "Step failed"
            assert "do-not-return" not in inspected.text
            assert "sensitive detail" not in inspected.text

            private = await client.get(
                project_path(other_auth, f"/runs/{run_id}/steps"), headers=other_auth
            )
            missing = await client.get(
                project_path(auth, f"/runs/{uuid4()}/steps"), headers=auth
            )
            assert private.status_code == 404
            assert missing.status_code == 404
