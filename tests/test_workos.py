import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import jwt
import pytest
from conftest import create_test_workspace
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select

from watchtower.api.auth import _verify_human_token
from watchtower.api.errors import ApiError
from watchtower.config import Settings
from watchtower.db.models import (
    InvitationAccess,
    MemberAccess,
    Project,
    ProjectMember,
    Tenant,
)
from watchtower.main import create_app


def test_workos_settings_require_a_complete_authentication_configuration():
    with pytest.raises(ValidationError, match="must be configured together"):
        Settings(
            workos_api_key="workos-api-key",
            workos_client_id="client-id",
            workos_cookie_password="cookie-password",
        )

    settings = Settings(
        workos_api_key="workos-api-key",
        workos_client_id="client-id",
        workos_cookie_password="cookie-password",
        workos_issuer="https://issuer.example.test",
    )
    assert settings.workos_issuer == "https://issuer.example.test"


async def test_workos_jwt_verification_checks_issuer_client_and_expiration(monkeypatch):
    signing_key = SimpleNamespace(key="public-key")
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=Settings(
                    workos_api_key="workos-api-key",
                    workos_issuer="https://issuer.example.test",
                    workos_client_id="client-123",
                    workos_cookie_password="cookie-password",
                ),
                jwks_client=SimpleNamespace(get_signing_key_from_jwt=lambda _token: signing_key),
            )
        )
    )
    claims = {
        "sub": "user-123",
        "iss": "https://issuer.example.test",
        "exp": int(datetime.now(UTC).timestamp()) + 60,
        "client_id": "client-123",
    }
    calls: list[tuple[str, object, dict[str, object]]] = []

    def decode(token, key, **kwargs):
        calls.append((token, key, kwargs))
        return claims

    monkeypatch.setattr("watchtower.api.auth.jwt.decode", decode)
    result = await _verify_human_token(request, "signed-workos-token")

    assert result == claims
    assert calls[0][0:2] == ("signed-workos-token", "public-key")
    assert calls[0][2]["algorithms"] == ["RS256"]
    assert calls[0][2]["issuer"] == "https://issuer.example.test"
    assert calls[0][2]["options"]["require"] == ["sub", "exp", "iss"]


async def test_workos_jwt_rejects_a_token_for_another_client(monkeypatch):
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=Settings(
                    workos_api_key="workos-api-key",
                    workos_issuer="https://issuer.example.test",
                    workos_client_id="client-123",
                    workos_cookie_password="cookie-password",
                ),
                jwks_client=SimpleNamespace(
                    get_signing_key_from_jwt=lambda _token: SimpleNamespace(key="public-key")
                ),
            )
        )
    )
    monkeypatch.setattr(
        "watchtower.api.auth.jwt.decode",
        lambda *_args, **_kwargs: {
            "sub": "user-123",
            "iss": "https://issuer.example.test",
            "exp": int(datetime.now(UTC).timestamp()) + 60,
            "client_id": "different-client",
        },
    )

    with pytest.raises(ApiError) as error:
        await _verify_human_token(request, "signed-workos-token")

    assert error.value.status_code == 401
    assert error.value.code == "unauthorized"


class FakeWorkOS:
    def __init__(
        self,
        *,
        user_id: str = "user-new",
        email: str = "new@example.com",
        organization_id: str | None = None,
        membership_rows: list[object] | None = None,
        invitation_id: str = "inv-test",
        session_authenticated: bool = True,
        created_organization_id: str = "org-created",
    ):
        self.user_id = user_id
        self.email = email
        self.organization_id = organization_id
        self.membership_rows = membership_rows or []
        self.invitation_id = invitation_id
        self.session_authenticated = session_authenticated
        self.created_organization_id = created_organization_id
        self.created_organizations: list[tuple[str, str]] = []
        self.added_memberships: list[tuple[str, str, str]] = []
        self.authenticated_codes: list[tuple[str, str | None]] = []
        self.sent_invitations: list[dict[str, str]] = []
        self.updated_memberships: list[tuple[str, str]] = []
        self.removed_memberships: list[str] = []
        self.client = SimpleNamespace(
            user_management=SimpleNamespace(load_sealed_session=self.load_sealed_session)
        )

    def load_sealed_session(self, *, sealed_session: str, cookie_password: str | None) -> object:
        assert sealed_session == "sealed-test-session"
        return SimpleNamespace(
            authenticate=lambda: SimpleNamespace(authenticated=self.session_authenticated),
            refresh=lambda: SimpleNamespace(
                authenticated=True,
                sealed_session="sealed-refreshed-session",
            ),
            unseal_data=lambda sealed, _password: {
                "access_token": (
                    "refreshed-access-token"
                    if sealed == "sealed-refreshed-session"
                    else "workos-access-token"
                )
            },
        )

    def login_url(self, *, state: str) -> str:
        return f"https://auth.example.test/login?state={state}"

    def authenticate(self, *, code: str, invitation_token: str | None) -> object:
        self.authenticated_codes.append((code, invitation_token))
        return SimpleNamespace(
            user=SimpleNamespace(id=self.user_id, email=self.email),
            organization_id=self.organization_id,
            sealed_session="sealed-test-session",
            refresh_token="refresh-test-token",
        )

    def memberships(
        self, *, user_id: str | None = None, organization_id: str | None = None
    ) -> list[object]:
        return [
            membership
            for membership in self.membership_rows
            if (user_id is None or getattr(membership, "user_id", None) == user_id)
            and (
                organization_id is None
                or getattr(membership, "organization_id", None) == organization_id
            )
        ]

    def create_organization(self, *, name: str, user_id: str) -> str:
        self.created_organizations.append((name, user_id))
        return self.created_organization_id

    def add_membership(self, *, user_id: str, organization_id: str, role: str) -> None:
        self.added_memberships.append((user_id, organization_id, role))
        self.membership_rows.append(
            SimpleNamespace(
                id="membership-created",
                user_id=user_id,
                organization_id=organization_id,
                status="active",
                role=SimpleNamespace(slug=role),
            )
        )

    def refresh_session(self, *, refresh_token: str, organization_id: str) -> object:
        assert refresh_token == "refresh-test-token"
        assert organization_id == self.created_organization_id
        return SimpleNamespace(sealed_session="sealed-org-session")

    def logout_url(self, *, session_id: str, return_to: str) -> str:
        return f"https://auth.example.test/logout?return_to={return_to}"

    def invitation(self, invitation_token: str) -> object:
        return SimpleNamespace(id=self.invitation_id)

    def send_invitation(
        self, *, email: str, organization_id: str, role: str, inviter_user_id: str
    ) -> object:
        self.sent_invitations.append(
            {
                "email": email,
                "organization_id": organization_id,
                "role": role,
                "inviter_user_id": inviter_user_id,
            }
        )
        return SimpleNamespace(id=self.invitation_id)

    def update_membership_role(self, *, membership_id: str, role: str) -> None:
        self.updated_memberships.append((membership_id, role))
        for membership in self.membership_rows:
            if getattr(membership, "id", None) == membership_id:
                membership.role = SimpleNamespace(slug=role)

    def remove_membership(self, membership_id: str) -> None:
        self.removed_memberships.append(membership_id)
        self.membership_rows = [
            membership
            for membership in self.membership_rows
            if getattr(membership, "id", None) != membership_id
        ]


@pytest.mark.usefixtures("configured_env")
async def test_login_sets_oauth_state_and_callback_onboards_first_user(
    service_urls, migrate_database
):
    await migrate_database(service_urls)
    app = create_app(
        Settings(
            **service_urls,
            workos_frontend_url="http://console.test/",
            session_cookie_secure=True,
        )
    )
    identity = FakeWorkOS()
    app.state.identity_provider = identity

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="https://api.test"
        ) as client:
            login = await client.get("/auth/login")
            state = client.cookies["watchtower_oauth_state"]
            assert login.status_code == 302
            assert "state=" in login.headers["location"]
            assert "httponly" in login.headers["set-cookie"].lower()
            assert "secure" in login.headers["set-cookie"].lower()

            callback = await client.get(
                "/auth/callback",
                params={"code": "auth-code", "state": state},
                follow_redirects=False,
            )
            assert callback.status_code == 303, callback.text

        async with app.state.session_factory() as session:
            tenant = await session.scalar(
                select(Tenant).where(Tenant.workos_org_id == "org-created")
            )
            assert tenant is not None
            project = await session.scalar(select(Project).where(Project.tenant_id == tenant.id))
            access = await session.get(MemberAccess, (tenant.id, "user-new"))

    assert callback.status_code == 303
    assert callback.headers["location"] == "http://console.test/"
    assert "wos_session=sealed-org-session" in callback.headers["set-cookie"]
    assert "watchtower_oauth_state" in callback.headers.get("set-cookie", "")
    assert identity.authenticated_codes == [("auth-code", None)]
    assert identity.created_organizations == [("new's organization", "user-new")]
    assert identity.added_memberships == [("user-new", "org-created", "admin")]
    assert project is not None and project.name == "Default"
    assert access is not None and access.scope == "all_projects"


@pytest.mark.usefixtures("configured_env")
async def test_concurrent_first_logins_create_one_workos_organization(
    service_urls, migrate_database
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    identity = FakeWorkOS(
        user_id="user-concurrent",
        email="concurrent@example.com",
        created_organization_id="org-concurrent",
    )
    app.state.identity_provider = identity

    async with app.router.lifespan_context(app):
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://api.test") as first,
            AsyncClient(transport=ASGITransport(app=app), base_url="http://api.test") as second,
        ):
            first.cookies.set("watchtower_oauth_state", "state-first")
            second.cookies.set("watchtower_oauth_state", "state-second")
            responses = await asyncio.gather(
                first.get(
                    "/auth/callback",
                    params={"code": "first-code", "state": "state-first"},
                    follow_redirects=False,
                ),
                second.get(
                    "/auth/callback",
                    params={"code": "second-code", "state": "state-second"},
                    follow_redirects=False,
                ),
            )

        async with app.state.session_factory() as session:
            tenants = list(
                (
                    await session.scalars(
                        select(Tenant).where(Tenant.created_by_user_id == "user-concurrent")
                    )
                ).all()
            )
            projects = list(
                (
                    await session.scalars(select(Project).where(Project.tenant_id == tenants[0].id))
                ).all()
            )

    assert [response.status_code for response in responses] == [303, 303]
    assert len(identity.created_organizations) == 1
    assert len(identity.added_memberships) == 1
    assert len(tenants) == len(projects) == 1


@pytest.mark.usefixtures("configured_env")
async def test_callback_rejects_mismatched_oauth_state(service_urls, migrate_database):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    identity = FakeWorkOS()
    app.state.identity_provider = identity

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            client.cookies.set("watchtower_oauth_state", "expected")
            response = await client.get(
                "/auth/callback",
                params={"code": "auth-code", "state": "wrong"},
            )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_oauth_state"
    assert identity.authenticated_codes == []


@pytest.mark.usefixtures("configured_env")
async def test_logout_clears_cookie_even_without_workos_configuration(
    service_urls, migrate_database
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, workos_frontend_url="http://console.test/"))

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            client.cookies.set(
                "wos_session",
                jwt.encode({"sid": "session-id"}, key="", algorithm="none"),
            )
            response = await client.post("/auth/logout", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "http://console.test/"
    assert "wos_session=" in response.headers["set-cookie"]
    assert "Max-Age=0" in response.headers["set-cookie"]


@pytest.mark.usefixtures("configured_env")
async def test_sealed_workos_session_authenticates_the_me_endpoint(
    service_urls, migrate_database, monkeypatch
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    identity = FakeWorkOS()
    app.state.identity_provider = identity

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            workspace = await create_test_workspace(client, "session-owner")
            tenant_id = workspace["X-Tenant-ID"]
            async with app.state.session_factory() as session:
                tenant = await session.get(Tenant, UUID(tenant_id))
                assert tenant is not None
                organization_id = tenant.workos_org_id
            identity.membership_rows.append(
                SimpleNamespace(
                    user_id="test-user",
                    organization_id=organization_id,
                    status="active",
                    role=SimpleNamespace(slug="admin"),
                )
            )

            async def fake_verify(_request, token: str) -> dict[str, object]:
                assert token == "workos-access-token"
                return {
                    "sub": "test-user",
                    "org_id": organization_id,
                    "role": "admin",
                }

            monkeypatch.setattr("watchtower.api.auth._verify_human_token", fake_verify)
            client.cookies.set("wos_session", "sealed-test-session")
            response = await client.get("/v1/me")

    assert response.status_code == 200
    assert response.json()["user_id"] == "test-user"
    assert response.json()["organization_name"] == "session-owner"
    assert response.json()["projects"] == [
        {"id": workspace["X-Test-Project-ID"], "name": "Default"}
    ]


@pytest.mark.usefixtures("configured_env")
async def test_expired_sealed_session_refreshes_and_rotates_the_cookie(
    service_urls, migrate_database, monkeypatch
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    identity = FakeWorkOS(session_authenticated=False)
    app.state.identity_provider = identity

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            workspace = await create_test_workspace(client, "refreshed-session")
            async with app.state.session_factory() as session:
                tenant = await session.get(Tenant, UUID(workspace["X-Tenant-ID"]))
                assert tenant is not None
                organization_id = tenant.workos_org_id
            identity.membership_rows.append(
                SimpleNamespace(
                    user_id="test-user",
                    organization_id=organization_id,
                    status="active",
                    role=SimpleNamespace(slug="admin"),
                )
            )

            async def fake_verify(_request, token: str) -> dict[str, object]:
                assert token == "refreshed-access-token"
                return {
                    "sub": "test-user",
                    "org_id": organization_id,
                    "role": "admin",
                }

            monkeypatch.setattr("watchtower.api.auth._verify_human_token", fake_verify)
            client.cookies.set("wos_session", "sealed-test-session")
            response = await client.get("/v1/me")

    assert response.status_code == 200
    assert "wos_session=sealed-refreshed-session" in response.headers["set-cookie"]


@pytest.mark.usefixtures("configured_env")
async def test_invitation_callback_applies_only_invited_project_access(
    service_urls, migrate_database
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    tenant_id = uuid4()
    first_project_id = uuid4()
    second_project_id = uuid4()
    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as session:
            tenant = Tenant(
                id=tenant_id,
                name="invited org",
                workos_org_id="org-invited",
                created_by_user_id="owner",
            )
            session.add(tenant)
            await session.flush()
            session.add_all(
                [
                    Project(id=first_project_id, tenant_id=tenant_id, name="Allowed"),
                    Project(id=second_project_id, tenant_id=tenant_id, name="Hidden"),
                    InvitationAccess(
                        workos_invitation_id="inv-test",
                        tenant_id=tenant_id,
                        scope="selected_projects",
                        project_ids=[str(first_project_id)],
                    ),
                ]
            )
            await session.commit()

        identity = FakeWorkOS(
            user_id="invitee",
            email="invitee@example.com",
            organization_id="org-invited",
        )
        app.state.identity_provider = identity
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            client.cookies.set("watchtower_oauth_state", "valid-state")
            callback = await client.get(
                "/auth/callback",
                params={
                    "code": "invite-code",
                    "state": "valid-state",
                    "invitation_token": "invite-token",
                },
                follow_redirects=False,
            )

        async with app.state.session_factory() as session:
            access = await session.get(MemberAccess, (tenant_id, "invitee"))
            project_members = list(
                (
                    await session.scalars(
                        select(ProjectMember).where(ProjectMember.workos_user_id == "invitee")
                    )
                ).all()
            )
            invitation_access = await session.get(InvitationAccess, "inv-test")

    assert callback.status_code == 303
    assert identity.authenticated_codes == [("invite-code", "invite-token")]
    assert access is not None and access.scope == "selected_projects"
    assert [membership.project_id for membership in project_members] == [first_project_id]
    assert invitation_access is None
    assert second_project_id not in {membership.project_id for membership in project_members}


@pytest.mark.usefixtures("configured_env")
async def test_callback_rejects_invitation_without_local_scope_record(
    service_urls, migrate_database
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    tenant_id = uuid4()
    organization_id = f"org-{uuid4().hex}"
    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as session:
            session.add(
                Tenant(
                    id=tenant_id,
                    name="organization",
                    workos_org_id=organization_id,
                    created_by_user_id="owner",
                )
            )
            await session.commit()
        app.state.identity_provider = FakeWorkOS(
            user_id="invitee",
            email="invitee@example.com",
            organization_id=organization_id,
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            client.cookies.set("watchtower_oauth_state", "valid-state")
            response = await client.get(
                "/auth/callback",
                params={
                    "code": "invite-code",
                    "state": "valid-state",
                    "invitation_token": "unknown-invite",
                },
            )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_invitation"


@pytest.mark.usefixtures("configured_env")
async def test_admin_invitation_is_scoped_to_projects_in_its_organization(
    service_urls, migrate_database, monkeypatch
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            workspace = await create_test_workspace(client, "invitation-owner")
            tenant_id = UUID(workspace["X-Tenant-ID"])
            default_project_id = UUID(workspace["X-Test-Project-ID"])
            second_project_id = uuid4()
            async with app.state.session_factory() as session:
                tenant = await session.get(Tenant, tenant_id)
                assert tenant is not None
                org_id = tenant.workos_org_id
                session.add(Project(id=second_project_id, tenant_id=tenant_id, name="Second"))
                await session.commit()

            identity = FakeWorkOS(
                membership_rows=[
                    SimpleNamespace(
                        id="admin-membership",
                        user_id="test-user",
                        organization_id=org_id,
                        status="active",
                        role=SimpleNamespace(slug="admin"),
                    )
                ]
            )
            app.state.identity_provider = identity

            async def fake_verify(_request, token: str) -> dict[str, object]:
                assert token == "workos-access-token"
                return {
                    "sub": "test-user",
                    "org_id": org_id,
                    "role": "admin",
                }

            monkeypatch.setattr("watchtower.api.auth._verify_human_token", fake_verify)
            client.cookies.set("wos_session", "sealed-test-session")
            invited = await client.post(
                "/v1/invitations",
                json={
                    "email": "project-member@example.com",
                    "role": "member",
                    "scope": "selected_projects",
                    "project_ids": [str(default_project_id), str(second_project_id)],
                },
            )
            foreign_project = await client.post(
                "/v1/invitations",
                json={
                    "email": "not-in-this-org@example.com",
                    "role": "member",
                    "scope": "selected_projects",
                    "project_ids": [str(uuid4())],
                },
            )
            async with app.state.session_factory() as session:
                access = await session.get(InvitationAccess, "inv-test")

    assert invited.status_code == 201
    assert invited.json()["scope"] == "selected_projects"
    assert access is not None
    assert set(access.project_ids) == {str(default_project_id), str(second_project_id)}
    assert foreign_project.status_code == 404
    assert len(identity.sent_invitations) == 1
    assert identity.sent_invitations[0]["organization_id"] == org_id


@pytest.mark.usefixtures("configured_env")
async def test_admin_can_update_and_remove_a_project_scoped_member(
    service_urls, migrate_database, monkeypatch
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            workspace = await create_test_workspace(client, "member-management")
            tenant_id = UUID(workspace["X-Tenant-ID"])
            project_id = uuid4()
            async with app.state.session_factory() as session:
                tenant = await session.get(Tenant, tenant_id)
                assert tenant is not None
                org_id = tenant.workos_org_id
                session.add(Project(id=project_id, tenant_id=tenant_id, name="Selected"))
                await session.commit()

            identity = FakeWorkOS(
                membership_rows=[
                    SimpleNamespace(
                        id="admin-membership",
                        user_id="test-user",
                        organization_id=org_id,
                        status="active",
                        role=SimpleNamespace(slug="admin"),
                    ),
                    SimpleNamespace(
                        id="member-membership",
                        user_id="member-user",
                        organization_id=org_id,
                        status="active",
                        role=SimpleNamespace(slug="member"),
                    ),
                ]
            )
            app.state.identity_provider = identity

            async def fake_verify(_request, token: str) -> dict[str, object]:
                assert token == "workos-access-token"
                return {
                    "sub": "test-user",
                    "org_id": org_id,
                    "role": "admin",
                }

            monkeypatch.setattr("watchtower.api.auth._verify_human_token", fake_verify)
            client.cookies.set("wos_session", "sealed-test-session")
            updated = await client.patch(
                "/v1/members/member-user",
                json={
                    "scope": "selected_projects",
                    "project_ids": [str(project_id)],
                },
            )
            removed = await client.delete("/v1/members/member-user")
            async with app.state.session_factory() as session:
                access = await session.get(MemberAccess, (tenant_id, "member-user"))
                assignments = list(
                    (
                        await session.scalars(
                            select(ProjectMember).where(
                                ProjectMember.workos_user_id == "member-user"
                            )
                        )
                    ).all()
                )

    assert updated.status_code == 200
    assert updated.json()["scope"] == "selected_projects"
    assert identity.updated_memberships == []
    assert removed.status_code == 204
    assert identity.removed_memberships == ["member-membership"]
    assert access is None
    assert assignments == []


@pytest.mark.usefixtures("configured_env")
async def test_project_listing_and_run_access_follow_workos_member_scope(
    service_urls, migrate_database, monkeypatch
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    tenant_id = uuid4()
    allowed_project_id = uuid4()
    hidden_project_id = uuid4()
    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as session:
            tenant = Tenant(
                id=tenant_id,
                name="scoped org",
                workos_org_id="org-scoped",
                created_by_user_id="owner",
            )
            session.add(tenant)
            await session.flush()
            session.add_all(
                [
                    Project(id=allowed_project_id, tenant_id=tenant_id, name="Allowed"),
                    Project(id=hidden_project_id, tenant_id=tenant_id, name="Hidden"),
                    MemberAccess(
                        tenant_id=tenant_id,
                        workos_user_id="member",
                        scope="selected_projects",
                    ),
                    ProjectMember(project_id=allowed_project_id, workos_user_id="member"),
                ]
            )
            await session.commit()

        identity = FakeWorkOS(
            user_id="member",
            membership_rows=[
                SimpleNamespace(
                    user_id="member",
                    organization_id="org-scoped",
                    status="active",
                    role=SimpleNamespace(slug="member"),
                )
            ],
        )
        app.state.identity_provider = identity
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:

            async def fake_verify(_request, token: str) -> dict[str, object]:
                assert token == "workos-access-token"
                return {
                    "sub": "member",
                    "org_id": "org-scoped",
                    "role": "member",
                }

            monkeypatch.setattr("watchtower.api.auth._verify_human_token", fake_verify)
            client.cookies.set("wos_session", "sealed-test-session")
            response = await client.get("/v1/projects")
            allowed_runs = await client.get(f"/v1/projects/{allowed_project_id}/runs")
            hidden_runs = await client.get(f"/v1/projects/{hidden_project_id}/runs")
            identity.membership_rows.clear()
            revoked_runs = await client.get(f"/v1/projects/{allowed_project_id}/runs")
            identity.membership_rows.append(
                SimpleNamespace(
                    user_id="member",
                    organization_id="org-scoped",
                    status="active",
                    role=SimpleNamespace(slug="member"),
                )
            )
            async with app.state.session_factory() as session:
                access = await session.get(MemberAccess, (tenant_id, "member"))
                assert access is not None
                await session.delete(access)
                await session.commit()
            no_access_projects = await client.get("/v1/projects")

    assert response.status_code == 200
    assert [project["id"] for project in response.json()] == [str(allowed_project_id)]
    assert str(hidden_project_id) not in response.text
    assert allowed_runs.status_code == 200
    assert hidden_runs.status_code == 404
    assert revoked_runs.status_code == 403
    assert revoked_runs.json()["error"]["code"] == "membership_required"
    assert no_access_projects.status_code == 200
    assert no_access_projects.json() == []


@pytest.mark.usefixtures("configured_env")
async def test_admin_authorization_does_not_accept_an_admin_from_another_org(
    service_urls, migrate_database, monkeypatch
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls))
    app.state.identity_provider = FakeWorkOS(
        membership_rows=[
            SimpleNamespace(
                id="foreign-membership",
                user_id="test-user",
                organization_id="org-not-this-tenant",
                status="active",
                role=SimpleNamespace(slug="admin"),
            )
        ]
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            workspace = await create_test_workspace(client, "membership-check")
            async with app.state.session_factory() as session:
                tenant = await session.get(Tenant, UUID(workspace["X-Tenant-ID"]))
                assert tenant is not None
                organization_id = tenant.workos_org_id

            async def fake_verify(_request, token: str) -> dict[str, object]:
                assert token == "workos-access-token"
                return {
                    "sub": "test-user",
                    "org_id": organization_id,
                    "role": "admin",
                }

            monkeypatch.setattr("watchtower.api.auth._verify_human_token", fake_verify)
            client.cookies.set("wos_session", "sealed-test-session")
            response = await client.get(
                "/v1/members",
            )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "membership_required"
