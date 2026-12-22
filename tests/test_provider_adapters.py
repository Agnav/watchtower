import json

import httpx
import pytest

from watchtower.providers.base import CompletionRequest, ProviderError
from watchtower.providers.fake import FakeProvider
from watchtower.providers.gemini import GeminiProvider
from watchtower.providers.openai_compat import OpenAICompatibleProvider


@pytest.mark.asyncio
async def test_fake_provider_local_chaos_controls_are_opt_in_and_deterministic():
    provider = FakeProvider(
        failure_probability=1,
        seed=7,
        tool_calls_enabled=True,
    )
    request = CompletionRequest(
        "fake",
        [{"role": "user", "content": "chaos-tool:run-1"}],
        tools=[
            {
                "name": "create_ticket",
                "parameters": {"type": "object"},
            }
        ],
    )
    with pytest.raises(ProviderError) as failed:
        await provider.complete(request)
    assert failed.value.kind == "transient"

    no_failures = FakeProvider(tool_calls_enabled=True)
    response = await no_failures.complete(request)
    assert response.tool_calls[0].name == "create_ticket"
    assert response.tool_calls[0].arguments["subject"] == "chaos-test ticket"

    ordinary = FakeProvider()
    plain_response = await ordinary.complete(request)
    assert plain_response.tool_calls == []
    assert plain_response.text == "Fake response"


def client_factory(handler):
    transport = httpx.MockTransport(handler)
    return lambda: httpx.AsyncClient(transport=transport)


@pytest.mark.asyncio
async def test_openai_compatible_adapter_normalizes_usage_and_tool_calls():
    seen_headers = {}
    seen_body = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(request.headers)
        seen_body.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Need a tool",
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "function": {
                                        "name": "lookup",
                                        "arguments": json.dumps({"id": "A-1"}),
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 17, "completion_tokens": 6},
            },
        )

    provider = OpenAICompatibleProvider(
        "https://provider.example/v1",
        client_factory=client_factory(handler),
    )
    result = await provider.complete(
        CompletionRequest("model-x", [{"role": "user", "content": "hi"}]),
        api_key="tenant-secret",
    )

    assert seen_headers["authorization"] == "Bearer tenant-secret"
    assert result.text == "Need a tool"
    assert result.input_tokens == 17
    assert result.output_tokens == 6
    assert result.tool_calls[0].arguments == {"id": "A-1"}
    replay_request = CompletionRequest(
        "model-x",
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call-2", "name": "lookup", "arguments": {"id": "A-2"}}],
            },
            {"role": "tool", "tool_call_id": "call-2", "content": "found"},
        ],
    )
    await provider.complete(replay_request)
    assert seen_body["messages"][0]["tool_calls"][0]["function"]["arguments"] == ('{"id": "A-2"}')
    assert seen_body["messages"][1]["tool_call_id"] == "call-2"


@pytest.mark.asyncio
async def test_openai_compatible_adapter_maps_retry_after_without_exposing_body():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "3"}, text="sensitive provider body")

    provider = OpenAICompatibleProvider(
        "https://provider.example/v1",
        client_factory=client_factory(handler),
    )
    with pytest.raises(ProviderError) as raised:
        await provider.complete(CompletionRequest("model-x", []))

    assert raised.value.kind == "transient"
    assert raised.value.retry_after == 3
    assert "sensitive" not in str(raised.value)


@pytest.mark.asyncio
async def test_gemini_adapter_normalizes_text_usage_and_tool_calls():
    seen_headers = {}
    seen_body = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(request.headers)
        seen_body.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "Checking"},
                                {"functionCall": {"name": "lookup", "args": {"id": "B-2"}}},
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 7},
            },
        )

    provider = GeminiProvider(client_factory=client_factory(handler))
    result = await provider.complete(
        CompletionRequest("model-y", [{"role": "user", "content": "look this up"}]),
        api_key="tenant-secret",
    )

    assert seen_headers["x-goog-api-key"] == "tenant-secret"
    assert result.text == "Checking"
    assert result.input_tokens == 20
    assert result.output_tokens == 7
    assert result.tool_calls[0].name == "lookup"
    request = CompletionRequest(
        "model-y",
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call-9", "name": "lookup", "arguments": {"id": "B-2"}}],
            },
            {"role": "tool", "tool_call_id": "call-9", "content": "found"},
        ],
    )
    await provider.complete(request, api_key="tenant-secret")
    assert seen_body["contents"][0]["parts"][0]["functionCall"]["name"] == "lookup"
    assert seen_body["contents"][1]["parts"][0]["functionResponse"]["name"] == "lookup"
