from collections.abc import Callable

import httpx

from watchtower.providers.base import CompletionRequest, CompletionResponse, ProviderError, ToolCall


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        timeout_s: float = 30,
    ) -> None:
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
        contents = []
        tool_names: dict[str, str] = {}
        for message in request.messages:
            role = message.get("role")
            if role == "system":
                continue
            if role == "assistant":
                parts: list[dict[str, object]] = []
                if message.get("content"):
                    parts.append({"text": str(message["content"])})
                calls = message.get("tool_calls", [])
                if isinstance(calls, list):
                    for call in calls:
                        if isinstance(call, dict):
                            call_id = str(call.get("id", ""))
                            name = str(call.get("name", ""))
                            tool_names[call_id] = name
                            parts.append(
                                {
                                    "functionCall": {
                                        "name": name,
                                        "args": call.get("arguments", {}),
                                    }
                                }
                            )
                contents.append({"role": "model", "parts": parts or [{"text": ""}]})
            elif role == "tool":
                call_id = str(message.get("tool_call_id", ""))
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": tool_names.get(call_id, call_id),
                                    "response": {"content": str(message.get("content", ""))},
                                }
                            }
                        ],
                    }
                )
            else:
                contents.append(
                    {
                        "role": "user",
                        "parts": [{"text": str(message.get("content") or "")}],
                    }
                )
        system = next(
            (
                str(message.get("content", ""))
                for message in request.messages
                if message.get("role") == "system"
            ),
            None,
        )
        body: dict[str, object] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": request.max_output_tokens},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if request.tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.get("name"),
                            "description": tool.get("description", ""),
                            "parameters": tool.get("parameters", {}),
                        }
                        for tool in request.tools
                    ]
                }
            ]
        token = api_key or self.api_key
        if not token:
            raise ProviderError("auth", "No Gemini credential is available")
        try:
            async with self.client_factory() as client:
                response = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{request.model}:generateContent",
                    headers={"x-goog-api-key": token},
                    json=body,
                )
        except httpx.TimeoutException as error:
            raise ProviderError("transient", "Provider request timed out") from error
        except httpx.HTTPError as error:
            raise ProviderError("transient", "Provider request failed") from error
        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderError("transient", f"Provider returned HTTP {response.status_code}")
        if response.status_code in (401, 403):
            raise ProviderError("auth", f"Provider returned HTTP {response.status_code}")
        if not response.is_success:
            raise ProviderError("permanent", f"Provider returned HTTP {response.status_code}")
        try:
            data = response.json()
            candidate = data["candidates"][0]
            parts = candidate["content"]["parts"]
            text = "".join(str(part.get("text", "")) for part in parts if "text" in part) or None
            calls = [
                ToolCall(
                    id=f"gemini-{index}",
                    name=part["functionCall"]["name"],
                    arguments=part["functionCall"].get("args", {}),
                )
                for index, part in enumerate(parts)
                if "functionCall" in part
            ]
            usage = data.get("usageMetadata", {})
            return CompletionResponse(
                text=text,
                tool_calls=calls,
                input_tokens=int(usage.get("promptTokenCount", 0)),
                output_tokens=int(usage.get("candidatesTokenCount", 0)),
                finish_reason=str(candidate.get("finishReason", "STOP")),
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ProviderError(
                "permanent", "Provider returned an invalid completion response"
            ) from error
