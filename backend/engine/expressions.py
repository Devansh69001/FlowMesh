"""A deliberately tiny, sandboxed expression evaluator.

Workflow authors need *some* expressive power (``score > 0.8 and
lower(category) == "billing"``) but handing user input to :func:`eval` or
:func:`exec` would hand them the whole interpreter.  Instead we parse the
expression with :mod:`ast` and walk it ourselves, refusing any construct that
is not on the allowlist.

Hard guarantees:

* Only the node types in :data:`_ALLOWED_NODES` are ever visited.
* Attribute access is rejected outright, which removes the entire
  ``().__class__.__bases__`` sandbox-escape family.
* Calls may only target the pure helper functions in :data:`SAFE_FUNCTIONS`;
  a call whose target is not a bare allowlisted ``Name`` is rejected.
* No imports, no comprehensions, no assignment, no lambdas, no f-strings,
  no walrus, no generators.
* AST node count, nesting depth, source length, string length and container
  size are all bounded, so a hostile expression cannot burn CPU or RAM.
"""

from __future__ import annotations

import ast
import math
import re
from typing import Any, Final

from backend.engine.errors import SecurityError, TransformError

MAX_EXPRESSION_LENGTH: Final = 2_000
MAX_AST_NODES: Final = 300
MAX_DEPTH: Final = 25
MAX_STRING_RESULT: Final = 20_000
MAX_CONTAINER_ITEMS: Final = 1_000
MAX_POW_EXPONENT: Final = 64


# --------------------------------------------------------------------------
# Safe builtin surface
# --------------------------------------------------------------------------
def _safe_len(value: Any) -> int:
    try:
        return len(value)
    except TypeError as exc:  # pragma: no cover - defensive
        raise TransformError(
            f"len() is not supported for {type(value).__name__}"
        ) from exc


def _safe_round(value: Any, ndigits: int = 0) -> Any:
    return round(float(value), int(ndigits))


def _safe_contains(haystack: Any, needle: Any) -> bool:
    try:
        return needle in haystack
    except TypeError:
        return False


def _safe_get(mapping: Any, key: Any, default: Any = None) -> Any:
    if isinstance(mapping, dict):
        return mapping.get(key, default)
    if isinstance(mapping, (list, tuple)) and isinstance(key, int):
        return mapping[key] if -len(mapping) <= key < len(mapping) else default
    return default


def _safe_split(value: Any, sep: Any = None) -> list[str]:
    text = str(value)
    parts = text.split(str(sep)) if sep is not None else text.split()
    return parts[:MAX_CONTAINER_ITEMS]


def _safe_join(sep: Any, items: Any) -> str:
    if not isinstance(items, (list, tuple)):
        raise TransformError("join() expects a list")
    out = str(sep).join(str(i) for i in list(items)[:MAX_CONTAINER_ITEMS])
    return out[:MAX_STRING_RESULT]


def _safe_slice(value: Any, start: Any = 0, end: Any = None) -> Any:
    start_i = int(start)
    end_i = None if end is None else int(end)
    try:
        return value[start_i:end_i]
    except TypeError as exc:
        raise TransformError("slice() expects a string or list") from exc


def _safe_pluck(items: Any, key: Any) -> list:
    """Collect one field from every object in a list.

    The sandbox has no comprehensions on purpose, so this covers the common
    "give me every body from this API response" case without one.
    """
    if not isinstance(items, (list, tuple)):
        raise TransformError("pluck() expects a list")
    out = []
    for item in list(items)[:MAX_CONTAINER_ITEMS]:
        if isinstance(item, dict):
            out.append(item.get(key))
        else:
            out.append(None)
    return out


def _safe_first(items: Any, default: Any = None) -> Any:
    if isinstance(items, (list, tuple, str)) and len(items):
        return items[0]
    return default


def _safe_last(items: Any, default: Any = None) -> Any:
    if isinstance(items, (list, tuple, str)) and len(items):
        return items[-1]
    return default


def _safe_regex_match(pattern: Any, value: Any) -> bool:
    pat = str(pattern)
    if len(pat) > 200:
        raise SecurityError("regex pattern too long")
    try:
        return re.search(pat, str(value)[:MAX_STRING_RESULT]) is not None
    except re.error as exc:
        raise TransformError(f"invalid regex: {exc}") from exc


SAFE_FUNCTIONS: Final[dict[str, Any]] = {
    "len": _safe_len,
    "abs": abs,
    "min": min,
    "max": max,
    "sum": lambda xs: sum(float(x) for x in list(xs)[:MAX_CONTAINER_ITEMS]),
    "round": _safe_round,
    "int": lambda v: int(float(v)),
    "float": lambda v: float(v),
    "str": lambda v: str(v)[:MAX_STRING_RESULT],
    "bool": bool,
    "lower": lambda v: str(v).lower()[:MAX_STRING_RESULT],
    "upper": lambda v: str(v).upper()[:MAX_STRING_RESULT],
    "strip": lambda v: str(v).strip()[:MAX_STRING_RESULT],
    "startswith": lambda v, p: str(v).startswith(str(p)),
    "endswith": lambda v, p: str(v).endswith(str(p)),
    "contains": _safe_contains,
    "get": _safe_get,
    "split": _safe_split,
    "join": _safe_join,
    "slice": _safe_slice,
    "matches": _safe_regex_match,
    "pluck": _safe_pluck,
    "first": _safe_first,
    "last": _safe_last,
    "sorted": lambda xs: sorted(list(xs)[:MAX_CONTAINER_ITEMS]),
    "keys": lambda d: sorted(d.keys()) if isinstance(d, dict) else [],
    "values": (
        lambda d: list(d.values())[:MAX_CONTAINER_ITEMS] if isinstance(d, dict) else []
    ),
    "is_empty": lambda v: v is None or v == "" or v == [] or v == {},
    "default": lambda v, d: d if (v is None or v == "") else v,
    "floor": lambda v: math.floor(float(v)),
    "ceil": lambda v: math.ceil(float(v)),
}

SAFE_CONSTANTS: Final[dict[str, Any]] = {"true": True, "false": False, "null": None}

_ALLOWED_NODES: Final[tuple[type[ast.AST], ...]] = (
    ast.Expression,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.UAdd,
    ast.BinOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
    ast.Call,
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Subscript,
    ast.Slice,
    ast.IfExp,
)


class SafeExpression:
    """A parsed, validated expression that can be evaluated repeatedly."""

    __slots__ = ("_tree", "source")

    def __init__(self, source: str) -> None:
        if not isinstance(source, str):
            raise TransformError("expression must be a string")
        if len(source) > MAX_EXPRESSION_LENGTH:
            raise SecurityError(
                f"expression exceeds {MAX_EXPRESSION_LENGTH} characters"
            )
        if "__" in source:
            # Belt and braces: attribute access is already rejected below.
            raise SecurityError("dunder identifiers are not permitted in expressions")
        try:
            tree = ast.parse(source, mode="eval")
        except SyntaxError as exc:
            raise TransformError(f"invalid expression syntax: {exc.msg}") from exc
        _validate_tree(tree)
        self.source = source
        self._tree = tree

    def evaluate(self, variables: dict[str, Any] | None = None) -> Any:
        return _Evaluator(variables or {}).visit(self._tree.body, depth=0)

    def referenced_names(self) -> set[str]:
        """Bare identifiers this expression reads.

        Excludes the safe-function table, so what comes back is the set of
        *variables* the expression depends on. Callers use it to order
        expressions by dependency instead of relying on dict key order.
        """
        return {
            node.id
            for node in ast.walk(self._tree)
            if isinstance(node, ast.Name) and node.id not in SAFE_FUNCTIONS
        }

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SafeExpression({self.source!r})"


def _validate_tree(tree: ast.Expression) -> None:
    for count, node in enumerate(ast.walk(tree), start=1):
        if count > MAX_AST_NODES:
            raise SecurityError(f"expression exceeds {MAX_AST_NODES} AST nodes")
        if isinstance(node, ast.Attribute):
            raise SecurityError("attribute access is not permitted in expressions")
        if not isinstance(node, _ALLOWED_NODES):
            raise SecurityError(
                f"{type(node).__name__} is not permitted in expressions"
            )
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise SecurityError(
                    "only direct calls to safe functions are permitted"
                )
            if node.func.id not in SAFE_FUNCTIONS:
                raise SecurityError(f"function '{node.func.id}' is not allowed")
            if node.keywords:
                raise SecurityError("keyword arguments are not permitted")
            if len(node.args) > 4:
                raise SecurityError("too many arguments")


class _Evaluator:
    """Recursive-descent evaluator over the pre-validated AST."""

    def __init__(self, variables: dict[str, Any]) -> None:
        self.variables = variables

    def visit(self, node: ast.AST, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise SecurityError("expression nesting too deep")
        method = getattr(self, f"_v_{type(node).__name__}", None)
        if method is None:
            raise SecurityError(f"{type(node).__name__} is not permitted")
        return method(node, depth + 1)

    # -- literals ---------------------------------------------------------
    def _v_Constant(self, node: ast.Constant, depth: int) -> Any:
        if isinstance(node.value, str) and len(node.value) > MAX_STRING_RESULT:
            raise SecurityError("string literal too long")
        return node.value

    def _v_List(self, node: ast.List, depth: int) -> list:
        if len(node.elts) > MAX_CONTAINER_ITEMS:
            raise SecurityError("list literal too large")
        return [self.visit(e, depth) for e in node.elts]

    def _v_Tuple(self, node: ast.Tuple, depth: int) -> list:
        return [self.visit(e, depth) for e in node.elts]

    def _v_Dict(self, node: ast.Dict, depth: int) -> dict:
        if len(node.keys) > MAX_CONTAINER_ITEMS:
            raise SecurityError("dict literal too large")
        out: dict = {}
        for key_node, value_node in zip(node.keys, node.values, strict=True):
            if key_node is None:
                raise SecurityError("dict unpacking is not permitted")
            out[self.visit(key_node, depth)] = self.visit(value_node, depth)
        return out

    # -- names ------------------------------------------------------------
    def _v_Name(self, node: ast.Name, depth: int) -> Any:
        name = node.id
        if name in self.variables:
            return self.variables[name]
        if name in SAFE_CONSTANTS:
            return SAFE_CONSTANTS[name]
        if name in SAFE_FUNCTIONS:
            raise TransformError(f"'{name}' is a function and must be called")
        raise TransformError(f"unknown variable '{name}'")

    # -- operators --------------------------------------------------------
    def _v_BoolOp(self, node: ast.BoolOp, depth: int) -> Any:
        if isinstance(node.op, ast.And):
            result: Any = True
            for value in node.values:
                result = self.visit(value, depth)
                if not result:
                    return result
            return result
        result = False
        for value in node.values:
            result = self.visit(value, depth)
            if result:
                return result
        return result

    def _v_UnaryOp(self, node: ast.UnaryOp, depth: int) -> Any:
        operand = self.visit(node.operand, depth)
        if isinstance(node.op, ast.Not):
            return not operand
        if isinstance(node.op, ast.USub):
            return -_as_number(operand)
        return +_as_number(operand)

    def _v_BinOp(self, node: ast.BinOp, depth: int) -> Any:
        left = self.visit(node.left, depth)
        right = self.visit(node.right, depth)
        op = node.op
        if isinstance(op, ast.Add):
            if isinstance(left, str) or isinstance(right, str):
                out = f"{left}{right}"
                if len(out) > MAX_STRING_RESULT:
                    raise SecurityError("string result too large")
                return out
            if isinstance(left, list) and isinstance(right, list):
                out_list = left + right
                if len(out_list) > MAX_CONTAINER_ITEMS:
                    raise SecurityError("list result too large")
                return out_list
            return _as_number(left) + _as_number(right)
        if isinstance(op, ast.Mult):
            # Refuse sequence repetition: "a" * 10**9 is a memory bomb.
            if isinstance(left, (str, list)) or isinstance(right, (str, list)):
                raise SecurityError("sequence repetition is not permitted")
            return _as_number(left) * _as_number(right)
        left_n, right_n = _as_number(left), _as_number(right)
        if isinstance(op, ast.Sub):
            return left_n - right_n
        if isinstance(op, ast.Div):
            if right_n == 0:
                raise TransformError("division by zero")
            return left_n / right_n
        if isinstance(op, ast.FloorDiv):
            if right_n == 0:
                raise TransformError("division by zero")
            return left_n // right_n
        if isinstance(op, ast.Mod):
            if right_n == 0:
                raise TransformError("modulo by zero")
            return left_n % right_n
        if isinstance(op, ast.Pow):
            if abs(right_n) > MAX_POW_EXPONENT:
                raise SecurityError("exponent too large")
            return left_n**right_n
        raise SecurityError("operator is not permitted")

    def _v_Compare(self, node: ast.Compare, depth: int) -> Any:
        left = self.visit(node.left, depth)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = self.visit(comparator, depth)
            if not _compare(op, left, right):
                return False
            left = right
        return True

    def _v_IfExp(self, node: ast.IfExp, depth: int) -> Any:
        return (
            self.visit(node.body, depth)
            if self.visit(node.test, depth)
            else self.visit(node.orelse, depth)
        )

    def _v_Subscript(self, node: ast.Subscript, depth: int) -> Any:
        target = self.visit(node.value, depth)
        if isinstance(node.slice, ast.Slice):
            lower = self.visit(node.slice.lower, depth) if node.slice.lower else None
            upper = self.visit(node.slice.upper, depth) if node.slice.upper else None
            if node.slice.step is not None:
                raise SecurityError("slice steps are not permitted")
            try:
                return target[lower:upper]
            except TypeError as exc:
                raise TransformError("value is not sliceable") from exc
        key = self.visit(node.slice, depth)
        if isinstance(target, dict):
            if key not in target:
                raise TransformError(f"key '{key}' not found")
            return target[key]
        if isinstance(target, (list, tuple, str)):
            idx = int(key)
            if not -len(target) <= idx < len(target):
                raise TransformError(f"index {idx} out of range")
            return target[idx]
        raise TransformError(f"cannot index {type(target).__name__}")

    def _v_Call(self, node: ast.Call, depth: int) -> Any:
        func = SAFE_FUNCTIONS[node.func.id]  # validated in _validate_tree
        args = [self.visit(a, depth) for a in node.args]
        try:
            return func(*args)
        except (SecurityError, TransformError):
            raise
        except Exception as exc:
            raise TransformError(f"{node.func.id}() failed: {exc}") from exc


def _as_number(value: Any) -> float | int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError as exc:
            raise TransformError(f"'{value}' is not a number") from exc
    raise TransformError(f"cannot use {type(value).__name__} as a number")


def _compare(op: ast.cmpop, left: Any, right: Any) -> bool:
    if isinstance(op, ast.Eq):
        return bool(left == right)
    if isinstance(op, ast.NotEq):
        return bool(left != right)
    if isinstance(op, ast.Is):
        return left is right
    if isinstance(op, ast.IsNot):
        return left is not right
    if isinstance(op, ast.In):
        return _safe_contains(right, left)
    if isinstance(op, ast.NotIn):
        return not _safe_contains(right, left)
    # Ordering comparisons: coerce mismatched types to numbers when sensible.
    if isinstance(left, str) and isinstance(right, str):
        pair: tuple[Any, Any] = (left, right)
    else:
        pair = (_as_number(left), _as_number(right))
    a, b = pair
    if isinstance(op, ast.Lt):
        return a < b
    if isinstance(op, ast.LtE):
        return a <= b
    if isinstance(op, ast.Gt):
        return a > b
    if isinstance(op, ast.GtE):
        return a >= b
    raise SecurityError("comparison operator is not permitted")


def evaluate_expression(source: str, variables: dict[str, Any] | None = None) -> Any:
    """Parse and evaluate ``source`` in one shot."""
    return SafeExpression(source).evaluate(variables)
