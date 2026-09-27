"""Provider registry.

``get_provider(name)`` is the only way the engine obtains a model client.
Unknown names raise instead of silently falling back, so a typo in a node
config is a loud validation error rather than a surprise vendor call.
"""

from __future__ import annotations

from backend.config import settings
from backend.engine.errors import NodeConfigurationError
from backend.providers.base import (
    ChatMessage,
    CompletionRequest,
    LLMProvider,
    LLMResponse,
    TokenUsage,
)
from backend.providers.mock import MockProvider
from backend.providers.ollama import OllamaProvider
from backend.providers.openai_compatible import OpenAICompatibleProvider

SUPPORTED_PROVIDERS = ("mock", "openai", "ollama")

_cache: dict[str, LLMProvider] = {}


def build_provider(name: str, model: str | None = None) -> LLMProvider:
    """Construct a provider instance from environment configuration."""
    key = (name or settings.llm_provider).strip().lower()

    if key == "mock":
        return MockProvider(model=model or settings.llm_model or "mock-small")
    if key == "openai":
        return OpenAICompatibleProvider(
            model=model or settings.openai_model,
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
        )
    if key == "ollama":
        return OllamaProvider(
            model=model or settings.ollama_model,
            base_url=settings.ollama_base_url,
        )
    raise NodeConfigurationError(
        f"unknown LLM provider '{name}'; supported providers are "
        f"{', '.join(SUPPORTED_PROVIDERS)}",
        details={"supported": list(SUPPORTED_PROVIDERS)},
    )


def get_provider(name: str | None = None, model: str | None = None) -> LLMProvider:
    """Cached provider lookup. Providers are stateless, so sharing is safe."""
    resolved = (name or settings.llm_provider).strip().lower()
    cache_key = f"{resolved}:{model or ''}"
    if cache_key not in _cache:
        _cache[cache_key] = build_provider(resolved, model)
    return _cache[cache_key]


def clear_provider_cache() -> None:
    _cache.clear()


__all__ = [
    "SUPPORTED_PROVIDERS",
    "ChatMessage",
    "CompletionRequest",
    "LLMProvider",
    "LLMResponse",
    "MockProvider",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "TokenUsage",
    "build_provider",
    "clear_provider_cache",
    "get_provider",
]
