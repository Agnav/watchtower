import asyncio
import random
from collections.abc import Sequence
from typing import Any

from watchtower.providers.base import (
    CompletionRequest,
    CompletionResponse,
    ProviderError,
    ToolCall,
)


class FakeProvider:
    name = "fake"

    def __init__(
        self,
        responses: Sequence[CompletionResponse] | None = None,
        *,
        latency_s: float = 0,
        input_tokens: int = 10,
        output_tokens: int = 5,
        failure_at: dict[int, str] | None = None,
        failure_probability: float = 0,
        seed: int = 0,
        tool_calls_enabled: bool = False,
    ) -> None:
        self._responses = list(responses or [CompletionResponse(text="Fake response")])
        if not self._responses:
            raise ValueError("Fake provider requires at least one scripted response")
        self.latency_s = latency_s
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.failure_at = failure_at or {}
        self.failure_probability = failure_probability
        self._random = random.Random(seed)
        self.tool_calls_enabled = tool_calls_enabled
        self.calls = 0
        self.requests: list[CompletionRequest] = []

    async def complete(
        self,
        request: CompletionRequest,
        *,
        api_key: str | None = None,
    ) -> CompletionResponse:
        self.calls += 1
        self.requests.append(request)
        if self.latency_s:
            await asyncio.sleep(self.latency_s)

        failure_kind = self.failure_at.get(self.calls)
        if failure_kind is None and self._random.random() < self.failure_probability:
            failure_kind = "transient"
        if failure_kind is not None:
            raise ProviderError(failure_kind, f"Injected Fake provider failure: {failure_kind}")

        if self.tool_calls_enabled and request.tools and _is_tool_scenario(request):
            tool_name = str(request.tools[0].get("name", ""))
            if tool_name == "create_ticket" and not any(
                message.get("role") == "tool" for message in request.messages
            ):
                return CompletionResponse(
                    text=None,
                    tool_calls=[
                        tool_call(
                            tool_name,
                            {
                                "subject": "chaos-test ticket",
                                "description": "idempotency verification",
                            },
                            call_id="chaos-ticket",
                        )
                    ],
                    input_tokens=self.input_tokens,
                    output_tokens=self.output_tokens,
                    finish_reason="tool_calls",
                )

        response_index = min(self.calls - 1, len(self._responses) - 1)
        scripted = self._responses[response_index]
        return CompletionResponse(
            text=scripted.text,
            tool_calls=scripted.tool_calls,
            input_tokens=scripted.input_tokens or self.input_tokens,
            output_tokens=scripted.output_tokens or self.output_tokens,
            finish_reason=scripted.finish_reason,
        )


def _is_tool_scenario(request: CompletionRequest) -> bool:
    for message in request.messages:
        content = message.get("content")
        if (
            message.get("role") == "user"
            and isinstance(content, str)
            and content.startswith("chaos-tool:")
        ):
            return True
    return False


class FakeCrashProvider(FakeProvider):
    """Test provider that crashes after a call without returning a result."""

    def __init__(self, *, crash_on_call: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.crash_on_call = crash_on_call

    async def complete(
        self,
        request: CompletionRequest,
        *,
        api_key: str | None = None,
    ) -> CompletionResponse:
        if self.calls + 1 == self.crash_on_call:
            self.calls += 1
            self.requests.append(request)
            raise SimulatedWorkerCrash
        return await super().complete(request, api_key=api_key)


class SimulatedWorkerCrash(BaseException):
    pass


def tool_call(
    name: str,
    arguments: dict[str, object],
    call_id: str = "fake-tool-call-1",
) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=arguments)
