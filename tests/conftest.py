import asyncio
import base64
import hashlib
import os
import secrets
from types import SimpleNamespace
from typing import Annotated
from uuid import UUID, uuid4

import pytest
from fastapi import Depends, Request
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from watchtower.api.auth import KEY_PREFIX_LENGTH, Principal, require_principal
from watchtower.core.secrets import encrypt_secret
from watchtower.db.models import ApiKey, ModelPrice, Project, ProviderCredential, Tenant
from watchtower.db.session import get_session


async def create_test_workspace(
    client: AsyncClient,
    name: str,
    *,
    workos_user_id: str = "test-user",
) -> dict[str, str]:
    """Create an organization, default project, and project API key directly in test setup."""
    transport = client._transport
    app = getattr(transport, "app", None)
    if app is None:
        raise RuntimeError("create_test_workspace requires an ASGI test transport")

    token = f"ag_live_{secrets.token_urlsafe(32)}"
    prefix = token[:KEY_PREFIX_LENGTH]
    tenant_id = uuid4()
    project_id = uuid4()
    if app.state.settings.master_key is None:
        app.state.settings.master_key = base64.b64encode(b"t" * 32).decode()
    async with app.state.session_factory() as session:
        tenant = Tenant(
            id=tenant_id,
            name=name,
            workos_org_id=f"org_{uuid4().hex}",
            created_by_user_id=workos_user_id,
        )
        project = Project(
            id=project_id,
            tenant_id=tenant_id,
            name="Default",
            submission_rate_limit=app.state.settings.submission_rate_limit,
            submission_rate_window_s=app.state.settings.submission_rate_window_s,
        )
        session.add(tenant)
        await session.flush()
        session.add(project)
        await session.flush()
        session.add(
            ApiKey(
                tenant_id=tenant_id,
                project_id=project_id,
                name="test key",
                created_by_user_id=workos_user_id,
                key_prefix=prefix,
                key_hash=hashlib.sha256(token.encode()).hexdigest(),
            )
        )
        session.add(
            ProviderCredential(
                tenant_id=tenant_id,
                provider="fake",
                encrypted_secret=encrypt_secret(
                    "test-fake-provider-key", app.state.settings.master_key
                ),
                key_last4="-key",
            )
        )
        await session.commit()
    return {
        "Authorization": f"Bearer {token}",
        "X-Tenant-ID": str(tenant_id),
        "X-Test-Project-ID": str(project_id),
    }


def project_path(auth: dict[str, str], resource: str) -> str:
    return f"/v1/projects/{auth['X-Test-Project-ID']}{resource}"


class FakeIdentityProvider:
    def memberships(
        self, *, user_id: str | None = None, organization_id: str | None = None
    ) -> list[object]:
        if user_id is None or organization_id is None:
            return []
        return [
            SimpleNamespace(
                id=f"membership-{user_id}",
                user_id=user_id,
                organization_id=organization_id,
                status="active",
                role=SimpleNamespace(slug="admin"),
                roles=[],
            )
        ]


def install_test_human_auth(app: object) -> None:
    app.state.identity_provider = FakeIdentityProvider()

    async def test_principal(
        request: Request,
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> Principal:
        tenant_header = request.headers.get("X-Tenant-ID")
        project_header = request.path_params.get("project_id")
        tenant_id = UUID(tenant_header) if tenant_header else None
        project_id = UUID(project_header) if isinstance(project_header, str) else None
        if tenant_id is None and project_id is not None:
            tenant_id = await session.scalar(
                select(Project.tenant_id).where(Project.id == project_id)
            )
        if tenant_id is None:
            raise RuntimeError("test request is missing its test organization")
        tenant = await session.get(Tenant, tenant_id)
        if tenant is None:
            raise RuntimeError("test organization does not exist")
        return Principal(
            tenant_id=tenant.id,
            actor_type="human",
            actor_id="test-user",
            role="admin",
            accessible_project_ids=None,
            project_id=project_id,
        )

    app.dependency_overrides[require_principal] = test_principal


async def upsert_test_model_price(
    app: object,
    *,
    model: str,
    tier: str = "default",
    input_micros_per_1k: int = 100,
    output_micros_per_1k: int = 200,
) -> None:
    async with app.state.session_factory() as session:
        price = await session.scalar(
            select(ModelPrice).where(ModelPrice.provider == "fake", ModelPrice.model == model)
        )
        if price is None:
            session.add(
                ModelPrice(
                    id=uuid4(),
                    provider="fake",
                    model=model,
                    tier=tier,
                    priority=0,
                    input_micros_per_1k=input_micros_per_1k,
                    output_micros_per_1k=output_micros_per_1k,
                )
            )
        else:
            price.tier = tier
            price.input_micros_per_1k = input_micros_per_1k
            price.output_micros_per_1k = output_micros_per_1k
            price.enabled = True
        await session.commit()


@pytest.fixture(scope="session")
def service_urls():
    with (
        PostgresContainer("postgres:16", driver="asyncpg") as postgres,
        RedisContainer("redis:7") as redis,
    ):
        pg_url = postgres.get_connection_url().replace(
            "postgresql+asyncpg://", "postgresql+asyncpg://"
        )
        redis_url = f"redis://{redis.get_container_host_ip()}:{redis.get_exposed_port(6379)}/0"
        yield {"database_url": pg_url, "redis_url": redis_url}


@pytest.fixture
def configured_env(service_urls, monkeypatch):
    monkeypatch.setenv("WATCHTOWER_DATABASE_URL", service_urls["database_url"])
    monkeypatch.setenv("WATCHTOWER_REDIS_URL", service_urls["redis_url"])


@pytest.fixture
def migrate_database():
    async def migrate(service_urls: dict[str, str]) -> None:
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
        from watchtower.db.models import ModelPrice

        engine = create_async_engine(service_urls["database_url"])
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            fake_price = await session.get(ModelPrice, UUID(int=0))
            if fake_price is None:
                fake_price = ModelPrice(
                    id=UUID(int=0),
                    provider="fake",
                    model="fake",
                    tier="test",
                    priority=0,
                    input_micros_per_1k=100,
                    output_micros_per_1k=200,
                )
                session.add(fake_price)
            else:
                fake_price.input_micros_per_1k = 100
                fake_price.output_micros_per_1k = 200
                fake_price.enabled = True
            await session.commit()
        await engine.dispose()

    return migrate
