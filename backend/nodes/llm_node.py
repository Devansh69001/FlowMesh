"""LLM node -- calls a model through the provider abstraction.

The node never imports a vendor SDK.  It builds a
:class:`CompletionRequest` and hands it to whichever provider the config (or
the deployment default) selects.
"""

from __future__ import annotations

import json
import re
from typing import Any

from backend.config import settings
from backend.engine.context import ExecutionContext
from backend.engine.errors import NodeConfigurationError, ProviderError
from backend.enums import NodeType, ValidationSeverity
from backend.nodes.base import (
    ConfigIssue,
    NodeHandler,
    NodeInput,
    NodeResult,
    coerce_float,
    coerce_int,
    issue,
    require_string,
)
from backend.providers import SUPPORTED_PROVIDERS, ChatMessage, CompletionRequest, get_provider
from backend.schemas.workflow import NodeDefinition

MAX_PROMPT_CHARS = 100_000
_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


class LLMNode(NodeHandler):
    type = NodeType.LLM
    label = "LLM"
    description = (
        "Calls a language model through a vendor-neutral provider "
        "(OpenAI-compatible, Ollama, or the deterministic mock)."
    )
    category = "model"
    config_schema = {
        "provider": {
            "type": "string",
            "enum": list(SUPPORTED_PROVIDERS),
            "description": "Leave blank to use the deployment default.",
        },
        "model": {"type": "string", "description": "Provider-specific model id."},
        "system_prompt": {"type": "string", "widget": "textarea"},
        "prompt": {
            "type": "string",
            "widget": "textarea",
            "required": True,
            "description": "Supports {{ input.x }} and {{ nodes.id.output.y }}.",
        },
        "temperature": {"type": "number", "default": 0.2, "min": 0, "max": 2},
        "max_tokens": {"type": "integer", "default": 512, "min": 1, "max": 8192},
        "response_format": {"type": "string", "enum": ["text", "json"], "default": "text"},
        "json_keys": {
            "type": "array",
            "description": "Keys the JSON response must contain.",
        },
        "mock_response": {
            "type": "object",
            "description": "Scripted response used by the mock provider only.",
        },
        "simulate": {
            "type": "object",
            "description": (
                "Mock-provider fault injection: "
                "{fail_times, error, delay_seconds, key}."
            ),
        },
    }

    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        config = node.config
        issues: list[ConfigIssue] = list(require_string(config, "prompt"))

        provider = config.get("provider")
        if provider is not None and (
            not isinstance(provider, str)
            or provider.lower() not in SUPPORTED_PROVIDERS
        ):
            issues.append(
                issue(
                    "invalid_provider",
                    f"provider must be one of {list(SUPPORTED_PROVIDERS)}",
                    path="provider",
                )
            )

        temperature = config.get("temperature")
        if temperature is not None:
            try:
                value = float(temperature)
                if not 0.0 <= value <= 2.0:
                    raise ValueError
            except (TypeError, ValueError):
                issues.append(
                    issue(
                        "invalid_config",
                        "temperature must be a number between 0 and 2",
                        path="temperature",
                    )
                )

        max_tokens = config.get("max_tokens")
        if max_tokens is not None:
            try:
                value_i = int(max_tokens)
                if not 1 <= value_i <= 8192:
                    raise ValueError
            except (TypeError, ValueError):
                issues.append(
                    issue(
                        "invalid_config",
                        "max_tokens must be an integer between 1 and 8192",
                        path="max_tokens",
                    )
                )

        response_format = config.get("response_format", "text")
        if response_format not in ("text", "json"):
            issues.append(
                issue(
                    "invalid_config",
                    "response_format must be 'text' or 'json'",
                    path="response_format",
                )
            )

        json_keys = config.get("json_keys")
        if json_keys is not None and not isinstance(json_keys, list):
            issues.append(
                issue("invalid_config", "json_keys must be a list", path="json_keys")
            )
        if json_keys and response_format != "json":
            issues.append(
                issue(
                    "config_ignored",
                    "json_keys only applies when response_format is 'json'",
                    path="json_keys",
                    severity=ValidationSeverity.WARNING,
                )
            )

        effective_provider = (provider or settings.llm_provider).lower()
        if effective_provider == "openai" and not settings.openai_api_key:
            issues.append(
                issue(
                    "provider_unconfigured",
                    "this node targets the OpenAI-compatible provider but "
                    "OPENAI_API_KEY is not set; the run will fail",
                    path="provider",
                    severity=ValidationSeverity.WARNING,
                )
            )
        return issues

    async def run(
        self,
        node: NodeDefinition,
        config: dict[str, Any],
        inputs: NodeInput,
        context: ExecutionContext,
    ) -> NodeResult:
        prompt = config.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise NodeConfigurationError("LLM node requires a non-empty prompt")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise NodeConfigurationError(
                f"prompt is {len(prompt)} characters, which exceeds the "
                f"{MAX_PROMPT_CHARS} character limit"
            )

        provider_name = (config.get("provider") or settings.llm_provider).lower()
        provider = get_provider(provider_name, config.get("model") or None)

        messages: list[ChatMessage] = []
        system_prompt = config.get("system_prompt")
        if isinstance(system_prompt, str) and system_prompt.strip():
            messages.append(ChatMessage(role="system", content=system_prompt))
        messages.append(ChatMessage(role="user", content=prompt))

        response_format = config.get("response_format", "text")
        extra: dict[str, Any] = {}
        if config.get("mock_response") is not None:
            extra["mock_response"] = config["mock_response"]
        if config.get("simulate") is not None:
            extra["simulate"] = config["simulate"]
        if config.get("json_keys"):
            extra["json_keys"] = config["json_keys"]

        request = CompletionRequest(
            messages=messages,
            model=config.get("model") or None,
            temperature=coerce_float(config.get("temperature"), 0.2),
            max_tokens=coerce_int(config.get("max_tokens"), 512),
            response_format=response_format,
            timeout_seconds=min(
                node.effective_timeout, settings.llm_timeout_seconds
            ),
            extra=extra,
        )

        context.log(
            node.id,
            f"calling provider={provider.name} model={request.model or provider.model} "
            f"format={response_format}",
        )
        response = await provider.complete(request)

        output: dict[str, Any] = {
            "text": response.text,
            "model": response.model,
            "provider": response.provider,
            "finish_reason": response.finish_reason,
            "latency_ms": response.latency_ms,
            "usage": response.usage.to_dict(),
        }

        if response_format == "json":
            parsed = _parse_json(response.text, provider.name)
            required_keys = config.get("json_keys") or []
            missing = [k for k in required_keys if k not in parsed]
            if missing:
                raise ProviderError(
                    f"model response is missing required key(s): "
                    f"{', '.join(missing)}",
                    details={"missing": missing, "received_keys": sorted(parsed)},
                )
            output["json"] = parsed
            # Flatten one level so downstream nodes can write
            # {{ nodes.classify.category }} instead of ...output.json.category.
            for key, value in parsed.items():
                output.setdefault(str(key), value)

        return NodeResult(output=output, token_usage=response.usage.to_dict())


def _parse_json(text: str, provider_name: str) -> dict[str, Any]:
    """Parse a model's JSON reply, tolerating markdown fences.

    A malformed reply is raised as a retryable provider error: sampling is
    stochastic, so a second attempt often succeeds where the first did not.
    """
    candidate = (text or "").strip()
    fence = _JSON_FENCE.search(candidate)
    if fence:
        candidate = fence.group(1).strip()
    if not candidate:
        raise ProviderError(f"{provider_name} returned an empty response")

    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start == -1 or end <= start:
            raise ProviderError(
                f"{provider_name} did not return valid JSON",
                details={"excerpt": candidate[:300]},
            ) from None
        try:
            parsed = json.loads(candidate[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ProviderError(
                f"{provider_name} did not return valid JSON: {exc.msg}",
                details={"excerpt": candidate[:300]},
            ) from exc

    if not isinstance(parsed, dict):
        raise ProviderError(
            "expected a JSON object from the model, got "
            f"{type(parsed).__name__}",
            details={"excerpt": candidate[:300]},
        )
    return parsed
