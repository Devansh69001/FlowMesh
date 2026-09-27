"""Secret access, gated by an explicit allowlist.

A workflow can say ``{{ secrets.OPENAI_API_KEY }}``.  Without a gate that
would be an arbitrary-environment-read primitive: a workflow author could
exfiltrate ``DATABASE_URL`` or ``AWS_SECRET_ACCESS_KEY`` by echoing it into
an HTTP body.  So:

* only names listed in ``SECRET_ALLOWLIST`` can be read at all;
* resolved values are registered for redaction and scrubbed from every
  persisted log and API response;
* the API exposes secret *names* and whether they are set, never values.
"""

from __future__ import annotations

import os

from backend.config import settings
from backend.engine.errors import SecurityError

#: Names that are never readable even if someone adds them to the allowlist.
HARD_DENYLIST = frozenset(
    {
        "DATABASE_URL",
        "POSTGRES_PASSWORD",
        "SECRET_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_ACCESS_KEY_ID",
        "PATH",
        "PYTHONPATH",
        "HOME",
        "USERPROFILE",
    }
)

REDACTION_PLACEHOLDER = "***REDACTED***"


def is_allowed(name: str) -> bool:
    return name not in HARD_DENYLIST and name in settings.secret_allowlist_set


def get_secret(name: str) -> str:
    """Return an allowlisted secret, or raise :class:`SecurityError`."""
    if name in HARD_DENYLIST:
        raise SecurityError(
            f"secret '{name}' is permanently blocked from workflow access"
        )
    if name not in settings.secret_allowlist_set:
        raise SecurityError(
            f"secret '{name}' is not on SECRET_ALLOWLIST; add it to the "
            "environment allowlist to make it available to workflows"
        )
    value = os.environ.get(name, "")
    if not value:
        raise SecurityError(
            f"secret '{name}' is allowlisted but not set in the environment"
        )
    return value


def list_secret_names() -> list[dict[str, object]]:
    """Names and configured-ness only. Values never leave the process."""
    return [
        {"name": name, "configured": bool(os.environ.get(name))}
        for name in sorted(settings.secret_allowlist_set)
        if name not in HARD_DENYLIST
    ]


def redact(value: object, secrets: set[str]) -> object:
    """Recursively replace any occurrence of a known secret value."""
    if not secrets:
        return value
    if isinstance(value, str):
        out = value
        for secret in secrets:
            if secret and secret in out:
                out = out.replace(secret, REDACTION_PLACEHOLDER)
        return out
    if isinstance(value, dict):
        return {k: redact(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    return value
