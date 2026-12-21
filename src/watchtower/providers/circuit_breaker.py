import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _State:
    failures: int = 0
    opened_at: float | None = None
    probe_claimed: bool = False


class ProviderCircuitBreakers:
    """Per-process circuit breakers; each worker maintains independent state."""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        open_s: float = 30,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.open_s = open_s
        self.clock = clock
        self._states: dict[tuple[str, str, str | None], _State] = {}
        self._lock = threading.Lock()

    def allow(self, provider: str, *, tenant_id: str | None) -> bool:
        scope = ("tenant" if tenant_id is not None else "platform", provider, tenant_id)
        with self._lock:
            state = self._states.setdefault(scope, _State())
            if state.opened_at is None:
                return True
            if self.clock() - state.opened_at < self.open_s or state.probe_claimed:
                return False
            state.probe_claimed = True
            return True

    def is_available(self, provider: str, *, tenant_id: str | None) -> bool:
        scope = ("tenant" if tenant_id is not None else "platform", provider, tenant_id)
        with self._lock:
            state = self._states.get(scope)
            if state is None or state.opened_at is None:
                return True
            return self.clock() - state.opened_at >= self.open_s and not state.probe_claimed

    def success(self, provider: str, *, tenant_id: str | None) -> None:
        scope = ("tenant" if tenant_id is not None else "platform", provider, tenant_id)
        with self._lock:
            self._states[scope] = _State()

    def transient_failure(self, provider: str, *, tenant_id: str | None) -> None:
        scope = ("tenant" if tenant_id is not None else "platform", provider, tenant_id)
        with self._lock:
            state = self._states.setdefault(scope, _State())
            state.failures += 1
            if state.failures >= self.failure_threshold:
                state.opened_at = self.clock()
                state.probe_claimed = False

    def release_probe(self, provider: str, *, tenant_id: str | None) -> None:
        scope = ("tenant" if tenant_id is not None else "platform", provider, tenant_id)
        with self._lock:
            state = self._states.get(scope)
            if state is not None and state.opened_at is not None:
                state.probe_claimed = False

    def snapshot(self) -> dict[tuple[str, str], float]:
        now = self.clock()
        result: dict[tuple[str, str], float] = {}
        with self._lock:
            for (scope, provider, _tenant_id), state in self._states.items():
                if state.opened_at is None:
                    value = 0.0
                elif now - state.opened_at < self.open_s:
                    value = 1.0
                else:
                    value = 2.0
                key = (scope, provider)
                result[key] = max(result.get(key, 0.0), value)
        return result


provider_circuit_breakers = ProviderCircuitBreakers()
