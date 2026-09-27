"""Vendor-neutral LLM provider interface.

The engine never imports a vendor SDK.  It talks to this interface, and a
provider is chosen per node (``config.provider``) or per deployment
(``LLM_PROVIDER``).  Adding a vendor means adding one subclass and one
registry entry -- nothing in the engine changes.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant"]


@dataclass(slots=True)
class ChatMessage:
    role: Role
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(slots=True)
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    #: True when the provider reported real counts, False when we estimated
    #: them locally.  The dashboard shows estimated usage differently so the
    #: numbers are never mistaken for billing data.
    reported: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "reported": self.reported,
        }


@dataclass(slots=True)
class LLMResponse:
    text: str
    model: str
    provider: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    finish_reason: str = "stop"
    latency_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "model": self.model,
            "provider": self.provider,
            "usage": self.usage.to_dict(),
            "finish_reason": self.finish_reason,
            "latency_ms": self.latency_ms,
        }


@dataclass(slots=True)
class CompletionRequest:
    messages: list[ChatMessage]
    model: str | None = None
    temperature: float = 0.2
    max_tokens: int = 512
    #: ``json`` asks the provider for a JSON object where supported.
    response_format: Literal["text", "json"] = "text"
    timeout_seconds: float = 60.0
    #: Provider-specific escape hatch, validated by each provider.
    extra: dict[str, Any] = field(default_factory=dict)


class LLMProvider(abc.ABC):
    """Minimal surface every provider must implement."""

    name: str = "base"

    def __init__(self, *, model: str, base_url: str = "", api_key: str = "") -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key

    @abc.abstractmethod
    async def complete(self, request: CompletionRequest) -> LLMResponse:
        """Run a chat completion."""

    async def health(self) -> dict[str, Any]:
        """Lightweight reachability probe used by ``GET /system/providers``."""
        return {"provider": self.name, "model": self.model, "status": "unknown"}

    def describe(self) -> dict[str, Any]:
        """Non-secret description. Never returns the API key."""
        return {
            "provider": self.name,
            "model": self.model,
            "base_url": self.base_url,
            "api_key_configured": bool(self._api_key),
        }


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 characters per token).

    Used only when a provider does not report usage.  Always flagged as
    estimated so it is never presented as an exact count.
    """
    if not text:
        return 0
    return max(1, len(text) // 4)
