from watchtower.config import Settings
from watchtower.providers.base import Provider
from watchtower.providers.fake import FakeProvider
from watchtower.providers.gemini import GeminiProvider
from watchtower.providers.openai_compat import OpenAICompatibleProvider


def build_provider_registry(settings: Settings) -> dict[str, Provider]:
    registry: dict[str, Provider] = {
        "fake": FakeProvider(
            latency_s=settings.fake_latency_s,
            failure_probability=settings.fake_failure_probability,
            seed=settings.fake_seed,
            tool_calls_enabled=settings.fake_tool_calls_enabled,
        )
    }
    if settings.openai_base_url:
        registry["openai_compat"] = OpenAICompatibleProvider(
            settings.openai_base_url,
            api_key=settings.openai_api_key,
        )
    registry["gemini"] = GeminiProvider(api_key=settings.gemini_api_key)
    return registry
