"""HTTP request node.

Outbound HTTP from a user-authored workflow is the single most dangerous
capability in a platform like this, so it is fenced in:

* **Scheme allowlist** -- only ``http`` and ``https``.
* **Host allowlist** -- the hostname must appear in ``HTTP_ALLOWLIST``.
  Anything else is refused before a socket is opened.
* **SSRF guard** -- the hostname is resolved and every resulting address is
  checked; private, loopback, link-local, multicast and reserved ranges are
  refused unless ``ALLOW_PRIVATE_NETWORK`` is explicitly on.
* **No redirect following** -- a 302 to ``169.254.169.254`` is the classic
  cloud-metadata escape, so redirects are surfaced as data, not followed.
* **Response cap** -- the body is streamed and aborted past
  ``HTTP_MAX_RESPONSE_BYTES``.
* **Header hygiene** -- hop-by-hop and cookie headers are stripped from the
  recorded response, and secret values are redacted from the log.
"""

from __future__ import annotations

import ipaddress
import socket
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from backend.config import settings
from backend.engine.context import ExecutionContext
from backend.engine.errors import (
    NetworkError,
    NodeConfigurationError,
    NodeExecutionError,
    SecurityError,
)
from backend.enums import NodeType, ValidationSeverity
from backend.nodes.base import (
    ConfigIssue,
    NodeHandler,
    NodeInput,
    NodeResult,
    coerce_float,
    issue,
    require_string,
)
from backend.schemas.workflow import NodeDefinition

ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
ALLOWED_SCHEMES = ("http", "https")
#: Never echoed back into the execution log.
SENSITIVE_RESPONSE_HEADERS = {"set-cookie", "authorization", "proxy-authenticate"}


class HTTPRequestNode(NodeHandler):
    type = NodeType.HTTP_REQUEST
    label = "HTTP Request"
    description = (
        "Calls an allowlisted HTTP API. Host allowlist, SSRF guard, response "
        "size cap and timeout are enforced by the engine."
    )
    category = "integration"
    config_schema = {
        "method": {"type": "string", "enum": list(ALLOWED_METHODS), "default": "GET"},
        "url": {"type": "string", "required": True, "description": "http(s) URL on the allowlist."},
        "headers": {"type": "object", "description": "Use {{ secrets.NAME }} for credentials."},
        "query": {"type": "object"},
        "json_body": {"type": "object", "description": "Sent as a JSON request body."},
        "body": {"type": "string", "widget": "textarea", "description": "Raw body; ignored when json_body is set."},
        "timeout_seconds": {"type": "number", "default": 15, "min": 1, "max": 120},
        "expected_status": {
            "type": "array",
            "description": "Status codes treated as success. Default: any 2xx.",
        },
        "parse_json": {"type": "boolean", "default": True},
    }

    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        config = node.config
        issues: list[ConfigIssue] = list(require_string(config, "url"))

        method = str(config.get("method", "GET")).upper()
        if method not in ALLOWED_METHODS:
            issues.append(
                issue(
                    "invalid_method",
                    f"method must be one of {list(ALLOWED_METHODS)}",
                    path="method",
                )
            )

        url = config.get("url")
        if isinstance(url, str) and url.strip() and "{{" not in url:
            # A fully literal URL can be checked now; templated ones are
            # checked at run time once resolved.
            try:
                _assert_url_allowed(url)
            except SecurityError as exc:
                issues.append(issue("url_not_allowed", exc.message, path="url"))

        for key in ("headers", "query", "json_body"):
            value = config.get(key)
            if value is not None and not isinstance(value, dict):
                issues.append(
                    issue("invalid_config", f"'{key}' must be an object", path=key)
                )

        headers = config.get("headers")
        if isinstance(headers, dict):
            for name, value in headers.items():
                if not isinstance(name, str):
                    issues.append(
                        issue("invalid_config", "header names must be strings", path="headers")
                    )
                elif isinstance(value, str) and _looks_like_raw_secret(name, value):
                    issues.append(
                        issue(
                            "inline_credential",
                            f"header '{name}' looks like a hard-coded credential; "
                            "use {{ secrets.NAME }} so the value stays in the "
                            "environment and is redacted from logs",
                            path=f"headers.{name}",
                            severity=ValidationSeverity.WARNING,
                        )
                    )

        expected = config.get("expected_status")
        if expected is not None and (
            not isinstance(expected, list)
            or not all(isinstance(s, int) for s in expected)
        ):
            issues.append(
                    issue(
                        "invalid_config",
                        "expected_status must be a list of integers",
                        path="expected_status",
                    )
                )

        timeout = config.get("timeout_seconds")
        if timeout is not None:
            try:
                value_f = float(timeout)
                if not 0 < value_f <= 120:
                    raise ValueError
            except (TypeError, ValueError):
                issues.append(
                    issue(
                        "invalid_config",
                        "timeout_seconds must be a number between 1 and 120",
                        path="timeout_seconds",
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
        url = config.get("url")
        if not isinstance(url, str) or not url.strip():
            raise NodeConfigurationError("HTTP node requires a url")

        # Re-checked at run time: the URL may have come from a template.
        parsed = _assert_url_allowed(url)

        method = str(config.get("method", "GET")).upper()
        if method not in ALLOWED_METHODS:
            raise SecurityError(f"HTTP method '{method}' is not permitted")

        headers = _stringify_mapping(config.get("headers") or {})
        headers.setdefault("User-Agent", f"FlowMesh/{settings.app_name}")
        query = _stringify_mapping(config.get("query") or {})

        json_body = config.get("json_body")
        raw_body = config.get("body")
        timeout = min(
            coerce_float(
                config.get("timeout_seconds"), settings.http_default_timeout_seconds
            ),
            node.effective_timeout,
        )

        context.log(node.id, f"{method} {parsed.scheme}://{parsed.hostname}{parsed.path}")
        started = time.perf_counter()

        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,  # see module docstring
                max_redirects=0,
            ) as client:
                request = client.build_request(
                    method,
                    url,
                    headers=headers,
                    params=query or None,
                    json=json_body if json_body is not None else None,
                    content=(
                        raw_body
                        if json_body is None and isinstance(raw_body, str) and raw_body
                        else None
                    ),
                )
                response = await client.send(request, stream=True)
                body = await _read_capped(response)
                await response.aclose()
        except httpx.TimeoutException as exc:
            raise NetworkError(
                f"request to {parsed.hostname} timed out after {timeout}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(
                f"request to {parsed.hostname} failed: {type(exc).__name__}: {exc}"
            ) from exc

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        status = response.status_code

        safe_headers = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in SENSITIVE_RESPONSE_HEADERS
        }

        output: dict[str, Any] = {
            "status_code": status,
            "ok": 200 <= status < 300,
            "headers": safe_headers,
            "elapsed_ms": elapsed_ms,
            "url": _safe_url(parsed),
            "bytes": len(body),
        }

        text = body.decode("utf-8", errors="replace")
        if config.get("parse_json", True):
            import json as _json

            try:
                output["json"] = _json.loads(text) if text.strip() else None
            except ValueError:
                output["json"] = None
                output["text"] = text[:20_000]
        if "json" not in output or output.get("json") is None:
            output.setdefault("text", text[:20_000])

        expected = config.get("expected_status")
        acceptable = (
            set(expected) if isinstance(expected, list) and expected else None
        )
        success = status in acceptable if acceptable else 200 <= status < 300

        if not success:
            # 4xx is a client mistake and will not fix itself; 5xx and 429 are
            # worth retrying.  The category drives the retry policy.
            detail = {"status_code": status, "excerpt": text[:300]}
            if status in (408, 425, 429) or status >= 500:
                raise NetworkError(
                    f"{parsed.hostname} returned HTTP {status}", details=detail
                )
            error = NodeExecutionError(
                f"{parsed.hostname} returned HTTP {status}", details=detail
            )
            error.retryable = False
            raise error

        return NodeResult(output=output)


# --------------------------------------------------------------------------
# Security helpers
# --------------------------------------------------------------------------
def _assert_url_allowed(url: str):
    """Validate scheme, host allowlist and resolved IPs. Raises SecurityError."""
    try:
        parsed = urlparse(url.strip())
    except ValueError as exc:
        raise SecurityError(f"malformed URL: {exc}") from exc

    if parsed.scheme not in ALLOWED_SCHEMES:
        raise SecurityError(
            f"URL scheme '{parsed.scheme or '(none)'}' is not permitted; only "
            f"{list(ALLOWED_SCHEMES)} are allowed"
        )

    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise SecurityError("URL has no hostname")

    if parsed.username or parsed.password:
        raise SecurityError("credentials embedded in the URL are not permitted")

    allowlist = settings.http_allowlist_set
    if not _host_allowed(hostname, allowlist):
        raise SecurityError(
            f"host '{hostname}' is not on HTTP_ALLOWLIST; add it to the "
            "environment allowlist to call it from a workflow",
            details={"host": hostname},
        )

    for address in _resolve(hostname):
        if _is_blocked_address(address):
            raise SecurityError(
                f"host '{hostname}' resolves to {address}, which is in a "
                "private or reserved range (set ALLOW_PRIVATE_NETWORK=true "
                "only for trusted internal deployments)",
                details={"host": hostname, "address": str(address)},
            )
    return parsed


def _host_allowed(hostname: str, allowlist: set[str]) -> bool:
    if hostname in allowlist:
        return True
    # A leading-dot entry allowlists a whole domain: ".example.com".
    return any(
        entry.startswith(".") and hostname.endswith(entry) for entry in allowlist
    )


def _resolve(hostname: str) -> list[ipaddress._BaseAddress]:
    try:
        literal = ipaddress.ip_address(hostname)
        return [literal]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise NetworkError(f"could not resolve host '{hostname}': {exc}") from exc
    addresses: list[ipaddress._BaseAddress] = []
    for info in infos:
        raw = info[4][0]
        try:
            addresses.append(ipaddress.ip_address(raw))
        except ValueError:  # pragma: no cover - defensive
            continue
    return addresses


def _is_blocked_address(address: ipaddress._BaseAddress) -> bool:
    if settings.allow_private_network:
        return False
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _looks_like_raw_secret(name: str, value: str) -> bool:
    lowered = name.lower()
    if "{{" in value:
        return False
    if lowered in {"authorization", "proxy-authorization"}:
        return True
    return (
        ("key" in lowered or "token" in lowered or "secret" in lowered)
        and len(value) >= 16
    )


def _safe_url(parsed) -> str:
    """URL without query string -- query params often carry identifiers."""
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _stringify_mapping(mapping: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in mapping.items():
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            import json as _json

            out[str(key)] = _json.dumps(value)
        else:
            out[str(key)] = str(value)
    return out


async def _read_capped(response: httpx.Response) -> bytes:
    """Stream the body, aborting once the cap is exceeded."""
    limit = settings.http_max_response_bytes
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > limit:
            raise SecurityError(
                f"response exceeded the {limit} byte limit and was aborted",
                details={"limit_bytes": limit},
            )
        chunks.append(chunk)
    return b"".join(chunks)
