import base64
from uuid import UUID

import httpx
import pytest
from httpcore import AsyncNetworkStream, ConnectError
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import watchtower.tools.executor as executor_module
from watchtower.config import Settings
from watchtower.core.secrets import decrypt_secret, encrypt_secret
from watchtower.db.models import Tool
from watchtower.main import create_app
from watchtower.tools.executor import _bounded_response_body, execute_tool
from watchtower.tools.security import GuardedNetworkBackend, peer_is_allowed, validate_tool_url

ADMIN_TOKEN = "test-admin-token"
MASTER_KEY = base64.b64encode(b"m" * 32).decode()


async def create_tenant(client: AsyncClient, name: str) -> tuple[UUID, dict[str, str]]:
    response = await client.post(
        "/v1/admin/tenants",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        json={"name": name},
    )
    tenant_id = UUID(response.json()["tenant_id"])
    api_key = response.json()["api_key"]
    return tenant_id, {"Authorization": f"Bearer {api_key}"}


@pytest.mark.usefixtures("configured_env")
async def test_tool_registry_encrypts_bearer_token_and_is_tenant_scoped(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN, master_key=MASTER_KEY))
    body = {
        "name": "create_ticket",
        "description": "Create a ticket",
        "url": "https://tools.example.test/tickets",
        "input_schema": {
            "type": "object",
            "properties": {"subject": {"type": "string"}},
            "required": ["subject"],
        },
        "auth": {"type": "bearer", "secret": "private-tool-token"},
        "timeout_ms": 2500,
    }

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tenant_id, auth = await create_tenant(client, "tools-owner")
            _, other_auth = await create_tenant(client, "tools-other")

            created = await client.post("/v1/tools", headers=auth, json=body)
            assert created.status_code == 201
            assert created.json()["auth_type"] == "bearer"
            assert "secret" not in created.text
            assert "private-tool-token" not in created.text

            listed = await client.get("/v1/tools", headers=auth)
            other_listed = await client.get("/v1/tools", headers=other_auth)
            assert [tool["name"] for tool in listed.json()] == ["create_ticket"]
            assert other_listed.json() == []

            async with app.state.session_factory() as session:
                stored = await session.scalar(select(Tool).where(Tool.tenant_id == tenant_id))
            assert stored is not None
            assert stored.auth_secret_encrypted != b"private-tool-token"
            assert decrypt_secret(stored.auth_secret_encrypted, MASTER_KEY) == "private-tool-token"

            hidden = await client.delete("/v1/tools/create_ticket", headers=other_auth)
            assert hidden.status_code == 404
            deleted = await client.delete("/v1/tools/create_ticket", headers=auth)
            assert deleted.status_code == 204
            assert (await client.get("/v1/tools", headers=auth)).json() == []


@pytest.mark.usefixtures("configured_env")
async def test_tool_registry_rejects_duplicate_names_and_requires_key_for_bearer(
    service_urls,
    migrate_database,
):
    await migrate_database(service_urls)
    app = create_app(Settings(**service_urls, admin_token=ADMIN_TOKEN))
    body = {
        "name": "lookup_order",
        "description": "Lookup an order",
        "url": "https://tools.example.test/orders",
        "input_schema": {"type": "object"},
    }

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            _, auth = await create_tenant(client, "duplicate-tools")
            assert (await client.post("/v1/tools", headers=auth, json=body)).status_code == 201
            duplicate = await client.post("/v1/tools", headers=auth, json=body)
            assert duplicate.status_code == 409

            bearer = body | {"name": "secure", "auth": {"type": "bearer", "secret": "token"}}
            unavailable = await client.post("/v1/tools", headers=auth, json=bearer)
            assert unavailable.status_code == 503
            invalid_url = body | {"name": "unsafe", "url": "http://127.0.0.1:8081/private"}
            rejected = await client.post("/v1/tools", headers=auth, json=invalid_url)
            assert rejected.status_code == 422
            invalid_schema = body | {"name": "bad-schema", "input_schema": {"type": "wrong"}}
            schema_response = await client.post("/v1/tools", headers=auth, json=invalid_schema)
            assert schema_response.status_code == 422


def test_tool_destination_policy_requires_https_except_exact_local_demo_url():
    with pytest.raises(ValueError):
        validate_tool_url("http://example.com/tool", local_demo=True)
    with pytest.raises(ValueError):
        validate_tool_url("http://mock-tools.evil:8081/tool", local_demo=True)
    with pytest.raises(ValueError):
        validate_tool_url("http://mock-tools:8081/tool", local_demo=False)
    validate_tool_url("https://tools.example.test/run", local_demo=False)
    validate_tool_url("http://mock-tools:8081/tools/create_ticket", local_demo=True)


def test_peer_policy_blocks_private_addresses_except_local_mock():
    assert not peer_is_allowed("tools.example.test", 443, ("127.0.0.1", 443), local_demo=True)
    assert not peer_is_allowed("tools.example.test", 443, ("10.1.2.3", 443), local_demo=True)
    assert not peer_is_allowed("tools.example.test", 443, ("169.254.169.254", 443), local_demo=True)
    assert not peer_is_allowed("mock-tools", 8081, ("169.254.1.2", 8081), local_demo=True)
    assert peer_is_allowed("mock-tools", 8081, ("172.20.0.4", 8081), local_demo=True)
    assert peer_is_allowed("tools.example.test", 443, ("93.184.216.34", 443), local_demo=False)
    assert not peer_is_allowed("tools.example.test", 443, ("::1", 443, 0, 0), local_demo=True)
    assert not peer_is_allowed("tools.example.test", 443, ("fc00::1", 443, 0, 0), local_demo=True)
    assert not peer_is_allowed("tools.example.test", 443, ("fe80::1", 443, 0, 0), local_demo=True)
    assert not peer_is_allowed(
        "tools.example.test",
        443,
        ("::ffff:169.254.169.254", 443, 0, 0),
        local_demo=True,
    )
    assert peer_is_allowed(
        "tools.example.test",
        443,
        ("2606:4700:4700::1111", 443, 0, 0),
        local_demo=False,
    )
    assert not peer_is_allowed("mock-tools", 8081, ("::1", 8081, 0, 0), local_demo=True)


class FakeStream:
    def __init__(self, peer: tuple[str, int]) -> None:
        self.peer = peer
        self.closed = False

    def get_extra_info(self, info: str):
        return self.peer if info == "server_addr" else None

    async def aclose(self) -> None:
        self.closed = True


class FakeBackend:
    def __init__(self, stream: FakeStream) -> None:
        self.stream = stream

    async def connect_tcp(self, *args, **kwargs) -> AsyncNetworkStream:
        return self.stream  # type: ignore[return-value]

    async def sleep(self, seconds: float) -> None:
        return None


@pytest.mark.asyncio
async def test_guarded_backend_closes_rejected_connected_peer():
    stream = FakeStream(("10.0.0.10", 443))
    backend = GuardedNetworkBackend(local_demo=False)
    backend.backend = FakeBackend(stream)  # type: ignore[assignment]

    with pytest.raises(ConnectError, match="non-public"):
        await backend.connect_tcp("tools.example.test", 443)
    assert stream.closed is True


class AsyncBytes(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_executor_validates_arguments_without_making_a_request():
    tool = Tool(
        name="create_ticket",
        description="Create ticket",
        url="https://tools.example.test/tickets",
        input_schema={"type": "object", "required": ["subject"]},
        auth_type="none",
        timeout_ms=1000,
    )

    result = await execute_tool(
        tool,
        {},
        run_id=UUID("b025a512-8d1d-4424-a30a-064415b5f3f3"),
        step_index=1,
        settings=Settings(master_key=MASTER_KEY),
    )
    assert result.is_error is True
    assert "subject" in result.content


@pytest.mark.asyncio
async def test_executor_sends_encrypted_bearer_token_and_stable_headers(monkeypatch):
    encrypted = encrypt_secret("private-token", MASTER_KEY)
    tool = Tool(
        name="create_ticket",
        description="Create ticket",
        url="https://tools.example.test/tickets",
        input_schema={"type": "object", "required": ["subject"]},
        auth_type="bearer",
        auth_secret_encrypted=encrypted,
        timeout_ms=1000,
    )
    run_id = UUID("b025a512-8d1d-4424-a30a-064415b5f3f3")
    observed: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(302, headers={"Location": "https://other.example.test/"})

    monkeypatch.setattr(
        executor_module,
        "make_guarded_transport",
        lambda settings: httpx.MockTransport(handler),
    )
    result = await execute_tool(
        tool,
        {"subject": "Demo"},
        run_id=run_id,
        step_index=3,
        settings=Settings(master_key=MASTER_KEY),
    )

    assert result.is_error is True
    assert len(observed) == 1
    assert observed[0].headers["Authorization"] == "Bearer private-token"
    assert observed[0].headers["Idempotency-Key"] == f"{run_id}:3"
    assert observed[0].headers["X-Watchtower-Run-Id"] == str(run_id)


@pytest.mark.asyncio
async def test_bounded_response_counts_decoded_bytes_and_adds_marker():
    response = httpx.Response(200, stream=AsyncBytes([b"a" * (256 * 1024 + 10)]))
    content, truncated = await _bounded_response_body(response)
    assert truncated is True
    assert len(content.removesuffix("\n[TRUNCATED: tool response exceeded 256 KB]")) == 256 * 1024
    assert content.endswith("[TRUNCATED: tool response exceeded 256 KB]")
