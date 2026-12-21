import asyncio
import random
from collections.abc import Sequence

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

        response_index = min(self.calls - 1, len(self._responses) - 1)
        scripted = self._responses[response_index]
        return CompletionResponse(
            text=scripted.text,
            tool_calls=scripted.tool_calls,
            input_tokens=scripted.input_tokens or self.input_tokens,
            output_tokens=scripted.output_tokens or self.output_tokens,
            finish_reason=scripted.finish_reason,
        )


class FakeCrashProvider(FakeProvider):
    """Test provider that crashes after a call without returning a result."""

    def __init__(self, *, crash_on_call: int, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.crash_on_call = crash_on_call

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        if self.calls + 1 == self.crash_on_call:
            self.calls += 1
            self.requests.append(request)
            raise SimulatedWorkerCrash
        return await super().complete(request)


class SimulatedWorkerCrash(BaseException):
    pass


def tool_call(
    name: str,
    arguments: dict[str, object],
    call_id: str = "fake-tool-call-1",
) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=arguments)
