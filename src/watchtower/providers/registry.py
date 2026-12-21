from watchtower.config import Settings
from watchtower.providers.base import Provider
from watchtower.providers.fake import FakeProvider
from watchtower.providers.gemini import GeminiProvider
from watchtower.providers.openai_compat import OpenAICompatibleProvider


def build_provider_registry(settings: Settings) -> dict[str, Provider]:
    registry: dict[str, Provider] = {"fake": FakeProvider()}
    if settings.openai_base_url:
        registry["openai_compat"] = OpenAICompatibleProvider(
            settings.openai_base_url,
            api_key=settings.openai_api_key,
        )
    registry["gemini"] = GeminiProvider(api_key=settings.gemini_api_key)
    return registry
