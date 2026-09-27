"""Local Ollama provider (``/api/chat``).

Lets the whole platform run with no vendor account at all, which matters for
air-gapped deployments and for anyone who does not want workflow payloads
leaving the machine.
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


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(
        self,
        *,
        model: str = "llama3.1",
        base_url: str = "http://localhost:11434",
        api_key: str = "",
    ) -> None:
        super().__init__(model=model, base_url=base_url, api_key=api_key)

    async def complete(self, request: CompletionRequest) -> LLMResponse:
        model = request.model or self.model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.to_dict() for m in request.messages],
            "stream": False,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
            },
        }
        if request.response_format == "json":
            payload["format"] = "json"

        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                response = await client.post(f"{self.base_url}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise NetworkError(
                f"ollama timed out after {request.timeout_seconds}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(
                f"could not reach ollama at {self.base_url}: {exc}"
            ) from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if response.status_code >= 400:
            raise ProviderError(
                f"ollama returned HTTP {response.status_code}",
                details={
                    "status_code": response.status_code,
                    "excerpt": response.text[:300],
                },
            )

        try:
            body = response.json()
            text = body["message"]["content"]
        except (KeyError, ValueError) as exc:
            raise ProviderError(
                "unexpected response shape from ollama",
                details={"excerpt": response.text[:300]},
            ) from exc

        # Ollama reports eval counts rather than "tokens", but they are the
        # model's own counters, so treat them as reported.
        prompt_tokens = int(body.get("prompt_eval_count") or 0)
        completion_tokens = int(body.get("eval_count") or 0)
        reported = bool(prompt_tokens or completion_tokens)
        if not reported:
            prompt_tokens = sum(estimate_tokens(m.content) for m in request.messages)
            completion_tokens = estimate_tokens(text)

        return LLMResponse(
            text=text,
            model=body.get("model", model),
            provider=self.name,
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                reported=reported,
            ),
            finish_reason=body.get("done_reason", "stop"),
            latency_ms=latency_ms,
        )

    async def health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.get(f"{self.base_url}/api/tags")
            if response.status_code >= 400:
                return {
                    "provider": self.name,
                    "model": self.model,
                    "status": "error",
                    "detail": f"HTTP {response.status_code}",
                }
            models = [m.get("name") for m in response.json().get("models", [])]
            return {
                "provider": self.name,
                "model": self.model,
                "status": "ready",
                "detail": f"{len(models)} model(s) pulled",
                "models": models[:20],
            }
        except httpx.HTTPError as exc:
            return {
                "provider": self.name,
                "model": self.model,
                "status": "unreachable",
                "detail": str(exc)[:200],
            }
