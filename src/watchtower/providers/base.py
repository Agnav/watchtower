from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class CompletionRequest:
    model: str
    messages: list[dict[str, object]]
    tools: list[dict[str, object]] = field(default_factory=list)
    max_output_tokens: int = 1024


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class CompletionResponse:
    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str = "stop"


class ProviderError(Exception):
    def __init__(self, kind: str, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


class Provider(Protocol):
    name: str

    async def complete(
        self,
        request: CompletionRequest,
        *,
        api_key: str | None = None,
    ) -> CompletionResponse: ...
