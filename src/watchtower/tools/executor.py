from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import httpx
from cryptography.exceptions import InvalidTag
from jsonschema import Draft202012Validator

from watchtower.config import Settings
from watchtower.core.secrets import SecretConfigurationError, decrypt_secret
from watchtower.db.models import Tool
from watchtower.tools.security import (
    GuardedNetworkBackend,
    ToolDestinationError,
    validate_tool_url,
)

MAX_RESPONSE_BYTES = 256 * 1024
TRUNCATION_MARKER = "\n[TRUNCATED: tool response exceeded 256 KB]"


def make_guarded_transport(settings: Settings) -> httpx.AsyncBaseTransport:
    transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False, http2=False)
    transport._pool._network_backend = GuardedNetworkBackend(  # type: ignore[attr-defined]
        local_demo=settings.local_demo
    )
    return transport


@dataclass(frozen=True)
class ToolExecutionResult:
    content: str
    is_error: bool = False
    error_class: str | None = None


@dataclass(frozen=True)
class ToolExecutionConfig:
    id: UUID
    name: str
    description: str
    url: str
    input_schema: dict[str, object]
    auth_type: str
    auth_secret_encrypted: bytes | None
    timeout_ms: int


async def _bounded_response_body(response: httpx.Response) -> tuple[str, bool]:
    body = bytearray()
    truncated = False
    async for chunk in response.aiter_bytes():
        remaining = MAX_RESPONSE_BYTES - len(body)
        if len(chunk) > remaining:
            body.extend(chunk[:remaining])
            truncated = True
            break
        body.extend(chunk)
        if len(body) == MAX_RESPONSE_BYTES:
            continue
    content = bytes(body).decode("utf-8", errors="replace")
    if truncated:
        content += TRUNCATION_MARKER
    return content, truncated


async def execute_tool(
    tool: Tool | ToolExecutionConfig,
    arguments: dict[str, object],
    *,
    run_id: UUID,
    step_index: int,
    settings: Settings,
) -> ToolExecutionResult:
    validate_tool_url(tool.url, local_demo=settings.local_demo)
    validator = Draft202012Validator(tool.input_schema)
    validation_error = next(iter(validator.iter_errors(cast(Any, arguments))), None)
    if validation_error is not None:
        return ToolExecutionResult(
            content=f"Tool arguments are invalid: {validation_error.message}",
            is_error=True,
        )

    headers = {
        "Idempotency-Key": f"{run_id}:{step_index}",
        "X-Watchtower-Run-Id": str(run_id),
    }
    if tool.auth_type == "bearer":
        if tool.auth_secret_encrypted is None:
            return ToolExecutionResult(
                content="Tool bearer credential is unavailable",
                is_error=True,
            )
        try:
            token = decrypt_secret(tool.auth_secret_encrypted, settings.master_key)
        except (ValueError, UnicodeDecodeError, InvalidTag, SecretConfigurationError):
            return ToolExecutionResult(
                content="Tool bearer credential cannot be decrypted",
                is_error=True,
            )
        headers["Authorization"] = f"Bearer {token}"
    elif tool.auth_type != "none":
        return ToolExecutionResult(content="Tool auth type is unsupported", is_error=True)

    timeout = httpx.Timeout(tool.timeout_ms / 1000)
    async with httpx.AsyncClient(
        transport=make_guarded_transport(settings),
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        try:
            async with client.stream("POST", tool.url, json=arguments, headers=headers) as response:
                content, _ = await _bounded_response_body(response)
                return ToolExecutionResult(
                    content=content,
                    is_error=not 200 <= response.status_code < 300,
                    error_class=(
                        "transient"
                        if response.status_code == 429 or response.status_code >= 500
                        else "permanent"
                        if not 200 <= response.status_code < 300
                        else None
                    ),
                )
        except httpx.TimeoutException:
            return ToolExecutionResult(
                content="Tool request timed out",
                is_error=True,
                error_class="transient",
            )
        except (httpx.HTTPError, ToolDestinationError):
            return ToolExecutionResult(
                content="Tool request failed",
                is_error=True,
                error_class="transient",
            )
