"""Deterministic offline provider.

This exists for three concrete reasons:

1. The example workflows and the evaluation harness must run in CI, where
   there is no API key and no network.
2. Reliability behaviour (retry, timeout, failure propagation) needs a way to
   fail *on purpose*, deterministically, without hammering a real vendor.
3. Tests must be reproducible.

It is a simulator and is labelled as one in every response
(``provider: "mock"``, ``simulated: true``).  Token counts it returns are
local estimates, never billing figures.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any

from backend.engine.errors import NetworkError, ProviderError
from backend.providers.base import (
    CompletionRequest,
    LLMProvider,
    LLMResponse,
    TokenUsage,
    estimate_tokens,
)

_STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "but",
    "of",
    "to",
    "in",
    "on",
    "for",
    "with",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "it",
    "this",
    "that",
    "as",
    "at",
    "by",
    "from",
    "we",
    "i",
    "you",
    "they",
    "he",
    "she",
}


class MockProvider(LLMProvider):
    """A seeded, deterministic stand-in for a real model."""

    name = "mock"

    #: Per-process counters so ``simulate.fail_times`` can fail the first N
    #: attempts of a given node and then succeed -- exactly what a retry test
    #: needs.
    _attempt_counters: dict[str, int] = {}

    def __init__(self, *, model: str = "mock-small", base_url: str = "", api_key: str = "") -> None:
        super().__init__(model=model, base_url=base_url, api_key=api_key)

    @classmethod
    def reset_counters(cls) -> None:
        cls._attempt_counters.clear()

    async def complete(self, request: CompletionRequest) -> LLMResponse:
        started = time.perf_counter()
        simulate: dict[str, Any] = dict(request.extra.get("simulate") or {})

        delay = float(simulate.get("delay_seconds", 0) or 0)
        if delay > 0:
            # Real await, so asyncio.wait_for timeouts are genuinely exercised.
            await asyncio.sleep(min(delay, 120.0))

        fail_times = int(simulate.get("fail_times", 0) or 0)
        if fail_times > 0:
            key = str(simulate.get("key") or self._fingerprint(request))
            seen = self._attempt_counters.get(key, 0) + 1
            self._attempt_counters[key] = seen
            if seen <= fail_times:
                kind = str(simulate.get("error", "network"))
                message = (
                    f"simulated {kind} failure (attempt {seen} of {fail_times} scripted failures)"
                )
                if kind == "provider":
                    raise ProviderError(message, details={"simulated": True})
                raise NetworkError(message, details={"simulated": True})

        scripted = request.extra.get("mock_response")
        if scripted is not None:
            text = (
                scripted if isinstance(scripted, str) else json.dumps(scripted, ensure_ascii=False)
            )
        elif request.response_format == "json":
            text = json.dumps(self._synthesise_json(request), ensure_ascii=False)
        else:
            text = self._synthesise_text(request)

        prompt_tokens = sum(estimate_tokens(m.content) for m in request.messages)
        completion_tokens = estimate_tokens(text)
        return LLMResponse(
            text=text,
            model=request.model or self.model,
            provider=self.name,
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                reported=False,
            ),
            finish_reason="stop",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    async def health(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "model": self.model,
            "status": "ready",
            "detail": "deterministic offline simulator",
        }

    def describe(self) -> dict[str, Any]:
        return super().describe() | {"simulated": True}

    # -- deterministic synthesis -----------------------------------------
    @staticmethod
    def _fingerprint(request: CompletionRequest) -> str:
        blob = "|".join(f"{m.role}:{m.content}" for m in request.messages)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _user_text(request: CompletionRequest) -> str:
        return "\n".join(m.content for m in request.messages if m.role == "user")

    def _keywords(self, text: str, limit: int = 5) -> list[str]:
        words = re.findall(r"[A-Za-z][A-Za-z'\-]{2,}", text.lower())
        counts: dict[str, int] = {}
        for word in words:
            if word in _STOPWORDS:
                continue
            counts[word] = counts.get(word, 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        return [w for w, _ in ranked[:limit]]

    def _synthesise_text(self, request: CompletionRequest) -> str:
        text = self._user_text(request)
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
        keywords = self._keywords(text)
        head = sentences[0][:220] if sentences else "No input text was provided."
        topics = ", ".join(keywords) if keywords else "none detected"
        return (
            f"[mock:{self.model}] Summary: {head}\n"
            f"Key topics: {topics}.\n"
            f"Source length: {len(text)} characters across "
            f"{len(sentences)} sentence(s)."
        )

    def _synthesise_json(self, request: CompletionRequest) -> dict[str, Any]:
        """Produce a JSON object that satisfies the requested key list.

        The prompt usually names the keys it wants.  We honour an explicit
        ``extra['json_keys']`` list when present, otherwise fall back to a
        generic analysis object.  Values are derived from the input, so the
        same input always yields the same output.
        """
        text = self._user_text(request)
        keywords = self._keywords(text)
        digest = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)

        requested_keys = request.extra.get("json_keys")
        if isinstance(requested_keys, list) and requested_keys:
            out: dict[str, Any] = {}
            for key in requested_keys[:20]:
                out[str(key)] = self._value_for_key(str(key), text, keywords, digest)
            return out

        return {
            "summary": (text[:200] or "no input"),
            "keywords": keywords,
            "sentiment": ["negative", "neutral", "positive"][digest % 3],
            "confidence": round(0.60 + (digest % 40) / 100.0, 2),
            "simulated": True,
        }

    def _value_for_key(self, key: str, text: str, keywords: list[str], digest: int) -> Any:
        lowered = key.lower()
        if "confidence" in lowered or "score" in lowered:
            return round(0.60 + (digest % 40) / 100.0, 2)
        if "priority" in lowered or "severity" in lowered:
            return ["low", "medium", "high", "urgent"][digest % 4]
        if "category" in lowered or "label" in lowered or "intent" in lowered:
            return ["billing", "technical", "account", "other"][digest % 4]
        if "sentiment" in lowered:
            return ["negative", "neutral", "positive"][digest % 3]
        if lowered.endswith("s") and (
            "keyword" in lowered or "topic" in lowered or "tag" in lowered or "item" in lowered
        ):
            return keywords
        if "email" in lowered:
            match = re.search(r"[\w.\-+]+@[\w\-]+\.[\w.\-]+", text)
            return match.group(0) if match else None
        if "url" in lowered or "website" in lowered or "domain" in lowered:
            match = re.search(r"https?://[^\s\"']+", text)
            return match.group(0) if match else None
        if "count" in lowered or "number" in lowered:
            return len(text.split())
        if "is_" in lowered or lowered.startswith("has"):
            return bool(digest % 2)
        if "summary" in lowered or "description" in lowered:
            return (text[:200] or "no input").strip()
        if "name" in lowered or "title" in lowered:
            return keywords[0].title() if keywords else "Unknown"
        return (text[:120] or "unknown").strip()
