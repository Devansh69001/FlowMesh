"""Provider for any OpenAI-compatible ``/chat/completions`` endpoint.

This covers OpenAI itself plus the many gateways that mirror its schema
(vLLM, LM Studio, Together, OpenRouter, Groq, LiteLLM ...).  The base URL is
configuration, never a hard-coded vendor.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from backend.engine.errors import NetworkError, ProviderError
from backend.providers.base import (
    CompletionRequest,
    LLMProvider,
    LLMResponse,
    TokenUsage,
    estimate_tokens,
)


class OpenAICompatibleProvider(LLMProvider):
    name = "openai"

    def __init__(
        self,
        *,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        api_key: str = "",
    ) -> None:
        super().__init__(model=model, base_url=base_url, api_key=api_key)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def complete(self, request: CompletionRequest) -> LLMResponse:
        if not self._api_key:
            raise ProviderError(
                "no API key configured for the OpenAI-compatible provider; set "
                "OPENAI_API_KEY or switch LLM_PROVIDER to 'mock'/'ollama'",
                details={"provider": self.name},
            )

        model = request.model or self.model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.to_dict() for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.response_format == "json":
            payload["response_format"] = {"type": "json_object"}

        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    headers=self._headers(),
                )
        except httpx.TimeoutException as exc:
            raise NetworkError(
                f"request to {self.name} timed out after "
                f"{request.timeout_seconds}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(f"could not reach {self.name}: {exc}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if response.status_code >= 400:
            # The body may echo back request content; keep only a short,
            # non-sensitive excerpt.
            raise ProviderError(
                f"{self.name} returned HTTP {response.status_code}",
                details={
                    "status_code": response.status_code,
                    "excerpt": response.text[:300],
                },
            )

        try:
            body = response.json()
            choice = body["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, ValueError) as exc:
            raise ProviderError(
                f"unexpected response shape from {self.name}",
                details={"excerpt": response.text[:300]},
            ) from exc

        raw_usage = body.get("usage") or {}
        if raw_usage:
            usage = TokenUsage(
                prompt_tokens=int(raw_usage.get("prompt_tokens", 0)),
                completion_tokens=int(raw_usage.get("completion_tokens", 0)),
                total_tokens=int(raw_usage.get("total_tokens", 0)),
                reported=True,
            )
        else:
            prompt_tokens = sum(estimate_tokens(m.content) for m in request.messages)
            completion_tokens = estimate_tokens(text)
            usage = TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                reported=False,
            )

        return LLMResponse(
            text=text,
            model=body.get("model", model),
            provider=self.name,
            usage=usage,
            finish_reason=choice.get("finish_reason", "stop"),
            latency_ms=latency_ms,
        )

    async def health(self) -> dict[str, Any]:
        if not self._api_key:
            return {
                "provider": self.name,
                "model": self.model,
                "status": "unconfigured",
                "detail": "no API key set",
            }
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(
                    f"{self.base_url}/models", headers=self._headers()
                )
            ok = response.status_code < 400
            return {
                "provider": self.name,
                "model": self.model,
                "status": "ready" if ok else "error",
                "detail": None if ok else f"HTTP {response.status_code}",
            }
        except httpx.HTTPError as exc:
            return {
                "provider": self.name,
                "model": self.model,
                "status": "unreachable",
                "detail": str(exc)[:200],
            }
