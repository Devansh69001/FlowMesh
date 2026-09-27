"""Reference resolution for node configuration.

Node configs are plain JSON.  Any string may embed references that are
resolved against the running execution's state just before the node fires:

``{{ input.customer.email }}``      the workflow trigger payload
``{{ nodes.classify.output.label }}``  another node's output
``{{ nodes.classify.label }}``      shorthand for the same thing
``{{ secrets.OPENAI_API_KEY }}``    an allowlisted environment secret
``{{= score > 0.8 }}``              a sandboxed expression (see expressions.py)

Rules:

* A string that is *exactly* one reference yields the referenced value with
  its original type (dict, list, int, bool ...).  Anything else is string
  interpolation.
* Unknown roots and missing paths raise :class:`TransformError` rather than
  silently producing ``None`` -- silent nulls are how workflows fail three
  nodes later with an unreadable error.
* Secret values are registered with the resolver so the execution recorder
  can redact them from every persisted log.
* There is no code execution path here: references are dictionary lookups
  and expressions go through the AST sandbox.
"""

from __future__ import annotations

import re
from typing import Any

from backend.engine.errors import SecurityError, TransformError
from backend.engine.expressions import SafeExpression

TEMPLATE_PATTERN = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
MAX_TEMPLATE_DEPTH = 12
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ReferenceResolver:
    """Resolves ``{{ ... }}`` references against an execution's state."""

    def __init__(
        self,
        *,
        trigger_input: Any,
        node_outputs: dict[str, Any],
        secret_lookup=None,
        extra_roots: dict[str, Any] | None = None,
    ) -> None:
        self.trigger_input = trigger_input
        self.node_outputs = node_outputs
        self._secret_lookup = secret_lookup
        self.extra_roots = extra_roots or {}
        # Every secret value handed out, so logs can be scrubbed.
        self.used_secret_values: set[str] = set()

    # -- public API -------------------------------------------------------
    def resolve(self, value: Any, _depth: int = 0) -> Any:
        """Recursively resolve every template inside ``value``."""
        if _depth > MAX_TEMPLATE_DEPTH:
            raise TransformError("configuration nesting is too deep")
        if isinstance(value, str):
            return self._resolve_string(value)
        if isinstance(value, dict):
            return {k: self.resolve(v, _depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            return [self.resolve(v, _depth + 1) for v in value]
        return value

    def variables(self) -> dict[str, Any]:
        """Variable bindings exposed to sandboxed expressions."""
        variables: dict[str, Any] = {
            "input": self.trigger_input,
            "nodes": {
                node_id: {"output": out} for node_id, out in self.node_outputs.items()
            },
        }
        variables.update(self.extra_roots)
        return variables

    # -- internals --------------------------------------------------------
    def _resolve_string(self, text: str) -> Any:
        matches = list(TEMPLATE_PATTERN.finditer(text))
        if not matches:
            return text

        # Exactly one template that spans the whole string -> keep the type.
        only = matches[0]
        if len(matches) == 1 and only.start() == 0 and only.end() == len(text):
            return self._resolve_one(only.group(1))

        def replace(match: re.Match[str]) -> str:
            resolved = self._resolve_one(match.group(1))
            return _stringify(resolved)

        return TEMPLATE_PATTERN.sub(replace, text)

    def _resolve_one(self, body: str) -> Any:
        expr = body.strip()
        if not expr:
            raise TransformError("empty template '{{ }}'")
        if expr.startswith("="):
            return self._evaluate_expression(expr[1:].strip())
        return self._resolve_path(expr)

    def _evaluate_expression(self, source: str) -> Any:
        try:
            return SafeExpression(source).evaluate(self.variables())
        except SecurityError:
            raise
        except TransformError as exc:
            raise TransformError(f"expression '{source}' failed: {exc.message}") from exc

    def _resolve_path(self, path: str) -> Any:
        parts = _split_path(path)
        root = parts[0]

        if root == "secrets":
            if len(parts) != 2:
                raise TransformError(
                    "secret references must be '{{ secrets.NAME }}'"
                )
            return self._resolve_secret(parts[1])

        if root == "input":
            return _walk(self.trigger_input, parts[1:], path)

        if root == "nodes":
            if len(parts) < 2:
                raise TransformError("node references need a node id")
            node_id = parts[1]
            if node_id not in self.node_outputs:
                raise TransformError(
                    f"'{node_id}' has no output yet -- is it upstream of this node?"
                )
            rest = parts[2:]
            # Both {{ nodes.a.output.x }} and {{ nodes.a.x }} are accepted.
            if rest and rest[0] == "output":
                rest = rest[1:]
            return _walk(self.node_outputs[node_id], rest, path)

        if root in self.extra_roots:
            return _walk(self.extra_roots[root], parts[1:], path)

        raise TransformError(
            f"unknown reference root '{root}' "
            "(expected input, nodes, secrets)"
        )

    def _resolve_secret(self, name: str) -> str:
        if self._secret_lookup is None:
            raise SecurityError("secret references are not available in this context")
        if not _IDENT.match(name):
            raise SecurityError(f"invalid secret name '{name}'")
        value = self._secret_lookup(name)
        if value:
            self.used_secret_values.add(value)
        return value


def _split_path(path: str) -> list[str]:
    """Split ``a.b[0].c`` into ``['a', 'b', '0', 'c']``."""
    normalised = path.replace("[", ".").replace("]", "")
    parts = [p.strip() for p in normalised.split(".") if p.strip()]
    if not parts:
        raise TransformError(f"invalid reference '{path}'")
    return parts


def _walk(value: Any, parts: list[str], original: str) -> Any:
    current = value
    for part in parts:
        if isinstance(current, dict):
            if part not in current:
                available = ", ".join(sorted(current)[:8]) or "<empty>"
                raise TransformError(
                    f"'{original}': key '{part}' not found (available: {available})"
                )
            current = current[part]
        elif isinstance(current, (list, tuple)):
            try:
                index = int(part)
            except ValueError as exc:
                raise TransformError(
                    f"'{original}': '{part}' is not a valid list index"
                ) from exc
            if not -len(current) <= index < len(current):
                raise TransformError(
                    f"'{original}': index {index} out of range "
                    f"(length {len(current)})"
                )
            current = current[index]
        else:
            raise TransformError(
                f"'{original}': cannot read '{part}' from {type(current).__name__}"
            )
    return current


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    import json

    return json.dumps(value, ensure_ascii=False, default=str)


def extract_references(value: Any) -> set[str]:
    """Collect every ``{{ nodes.<id> }}`` id referenced anywhere in ``value``.

    Used at validation time to verify that a node only reads from nodes that
    are genuinely upstream of it.
    """
    found: set[str] = set()

    def walk(item: Any, depth: int = 0) -> None:
        if depth > MAX_TEMPLATE_DEPTH:
            return
        if isinstance(item, str):
            for match in TEMPLATE_PATTERN.finditer(item):
                body = match.group(1).strip()
                candidates = (
                    re.findall(r"nodes\s*\[\s*['\"]([A-Za-z0-9_\-]+)['\"]\s*\]", body)
                    if body.startswith("=")
                    else []
                )
                if not body.startswith("="):
                    parts = _safe_split_path(body)
                    if len(parts) >= 2 and parts[0] == "nodes":
                        candidates = [parts[1]]
                found.update(candidates)
        elif isinstance(item, dict):
            for sub in item.values():
                walk(sub, depth + 1)
        elif isinstance(item, list):
            for sub in item:
                walk(sub, depth + 1)

    walk(value)
    return found


def _safe_split_path(path: str) -> list[str]:
    try:
        return _split_path(path)
    except TransformError:
        return []
