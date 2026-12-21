import json
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from watchtower.providers.base import CompletionRequest, CompletionResponse, ProviderError, ToolCall


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())


class OpenAICompatibleProvider:
    name = "openai_compat"

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        timeout_s: float = 30,
    ) -> None:
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("Compatible provider base URL must be absolute HTTP(S)")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.client_factory = client_factory or (
            lambda: httpx.AsyncClient(timeout=timeout_s, follow_redirects=False, trust_env=False)
        )

    async def complete(
        self,
        request: CompletionRequest,
        *,
        api_key: str | None = None,
    ) -> CompletionResponse:
        headers = {}
        token = api_key or self.api_key
        if token:
            headers["Authorization"] = f"Bearer {token}"
        messages = []
        for message in request.messages:
            normalized = dict(message)
            calls = normalized.get("tool_calls")
            if normalized.get("role") == "assistant" and isinstance(calls, list):
                normalized["tool_calls"] = [
                    {
                        "id": call.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": call.get("name", ""),
                            "arguments": json.dumps(call.get("arguments", {})),
                        },
                    }
                    for call in calls
                    if isinstance(call, dict)
                ]
            messages.append(normalized)
        body: dict[str, object] = {
            "model": request.model,
            "messages": messages,
            "max_tokens": request.max_output_tokens,
        }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.get("name"),
                        "description": tool.get("description", ""),
                        "parameters": tool.get("parameters", {}),
                    },
                }
                for tool in request.tools
            ]
        try:
            async with self.client_factory() as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=body,
                )
        except httpx.TimeoutException as error:
            raise ProviderError("transient", "Provider request timed out") from error
        except httpx.HTTPError as error:
            raise ProviderError("transient", "Provider request failed") from error
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderError(
                "transient",
                f"Provider returned HTTP {response.status_code}",
                _retry_after(response.headers.get("Retry-After")),
            )
        if response.status_code in (401, 403):
            raise ProviderError("auth", f"Provider returned HTTP {response.status_code}")
        if not response.is_success:
            raise ProviderError("permanent", f"Provider returned HTTP {response.status_code}")
        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
            usage = data.get("usage", {})
            calls = [
                ToolCall(
                    id=item["id"],
                    name=item["function"]["name"],
                    arguments=json.loads(item["function"]["arguments"]),
                )
                for item in message.get("tool_calls", [])
            ]
            return CompletionResponse(
                text=message.get("content"),
                tool_calls=calls,
                input_tokens=int(usage.get("prompt_tokens", 0)),
                output_tokens=int(usage.get("completion_tokens", 0)),
                finish_reason=str(choice.get("finish_reason", "stop")),
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ProviderError(
                "permanent", "Provider returned an invalid completion response"
            ) from error
