"""Security boundaries: the expression sandbox, SSRF defence and secrets.

These are the tests that matter most.  A regression here is not a bug, it is
a remote code execution or a credential leak, so each class states the
property it is defending.
"""

from __future__ import annotations

import pytest

from backend.engine.errors import SecurityError, TransformError
from backend.engine.executor import execute_graph
from backend.engine.expressions import SafeExpression, evaluate_expression
from backend.enums import ErrorCategory, ExecutionStatus
from backend.nodes.http_node import _assert_url_allowed, _is_blocked_address
from backend.services import secrets
from tests.conftest import make_graph

#: Every one of these must be refused. They are the standard escapes people
#: use against naive "sandboxes" built on eval().
ESCAPE_ATTEMPTS = [
    "__import__('os').system('echo pwned')",
    "().__class__.__bases__[0].__subclasses__()",
    "[].__class__.__mro__[1].__subclasses__()",
    "open('/etc/passwd').read()",
    "eval('1+1')",
    "exec('x=1')",
    "compile('1', '', 'eval')",
    "globals()",
    "locals()",
    "vars()",
    "dir()",
    "getattr(x, 'foo')",
    "type(1)",
    "input()",
    "x.__dict__",
    "x.__class__",
    "(lambda: 1)()",
    "[i for i in range(10)]",
    "{i: i for i in range(10)}",
    "(i for i in range(10))",
    "x := 5",
    "import os",
    "x.attribute",
    "'a' * 10 ** 9",
    "10 ** 10 ** 10",
    "print('x')",
    "breakpoint()",
    "help()",
    "memoryview(b'')",
    "bytearray(10**9)",
]


class TestExpressionSandbox:
    """Property: no expression can reach the interpreter or the host."""

    @pytest.mark.parametrize("source", ESCAPE_ATTEMPTS)
    def test_escape_attempts_are_refused(self, source):
        with pytest.raises((SecurityError, TransformError)):
            evaluate_expression(source, {"x": {"foo": 1}})

    def test_no_eval_or_exec_in_the_engine_source(self):
        """Grep-level guarantee, so a future refactor cannot reintroduce it."""
        import pathlib
        import re

        # Bare calls only: `re.compile` and `ast.parse` are qualified and safe,
        # a bare `eval(`/`exec(`/`compile(`/`__import__(` is not.
        unsafe_call = re.compile(r"(?<![\w.])(eval|exec|compile|__import__)\s*\(")
        engine_dir = pathlib.Path(__file__).resolve().parent.parent / "backend"
        offenders = []
        for path in engine_dir.rglob("*.py"):
            for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if unsafe_call.search(stripped):
                    offenders.append(f"{path.name}:{lineno}: {stripped[:80]}")
        assert not offenders, "unsafe dynamic execution found:\n" + "\n".join(offenders)

    def test_legitimate_expressions_still_work(self):
        assert evaluate_expression("2 + 3 * 4") == 14
        assert evaluate_expression("score > 0.8", {"score": 0.9}) is True
        assert evaluate_expression("lower(name)", {"name": "ACME"}) == "acme"
        assert evaluate_expression("d['a']['b']", {"d": {"a": {"b": 7}}}) == 7
        assert evaluate_expression("'yes' if f else 'no'", {"f": True}) == "yes"

    def test_resource_limits_are_enforced(self):
        with pytest.raises(SecurityError):
            SafeExpression("1 + " * 200 + "1")
        with pytest.raises(SecurityError):
            SafeExpression("x" * 2001)
        with pytest.raises(SecurityError):
            evaluate_expression("2 ** 1000")

    def test_unknown_function_is_refused(self):
        with pytest.raises(SecurityError):
            evaluate_expression("requests('http://x')")

    def test_unknown_variable_is_an_error_not_none(self):
        with pytest.raises(TransformError):
            evaluate_expression("mystery + 1")


class TestSSRFDefence:
    """Property: a workflow cannot reach a host the operator did not allow."""

    def test_host_must_be_on_the_allowlist(self):
        with pytest.raises(SecurityError) as excinfo:
            _assert_url_allowed("https://attacker.example.com/collect")
        assert "HTTP_ALLOWLIST" in str(excinfo.value)

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://example.com/x",
            "gopher://example.com/",
            "data:text/plain,hello",
            "//example.com/x",
        ],
    )
    def test_non_http_schemes_are_refused(self, url):
        with pytest.raises(SecurityError):
            _assert_url_allowed(url)

    def test_credentials_in_the_url_are_refused(self):
        with pytest.raises(SecurityError):
            _assert_url_allowed("https://user:pass@httpbin.org/get")

    def test_private_ranges_are_classified_as_blocked(self):
        """The classifier itself must recognise every dangerous range."""
        import ipaddress

        from backend.config import settings

        original = settings.allow_private_network
        settings.allow_private_network = False
        try:
            for address in (
                "127.0.0.1",
                "10.0.0.5",
                "192.168.1.1",
                "172.16.0.1",
                "169.254.169.254",  # cloud instance metadata
                "0.0.0.0",
                "::1",
                "fc00::1",
            ):
                assert _is_blocked_address(ipaddress.ip_address(address)), address
            assert not _is_blocked_address(ipaddress.ip_address("93.184.216.34"))
        finally:
            settings.allow_private_network = original

    def test_allowlisted_host_is_permitted(self):
        parsed = _assert_url_allowed("https://httpbin.org/get")
        assert parsed.hostname == "httpbin.org"

    async def test_blocked_host_fails_the_run_as_a_security_error(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "call",
                    "type": "http_request",
                    "config": {"method": "GET", "url": "https://{{ input.host }}/x"},
                },
                {"id": "end", "type": "output", "config": {"value": "x"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "call"},
                {"id": "e2", "source": "call", "target": "end"},
            ],
        )
        outcome = await execute_graph(graph, {"host": "evil.example.com"})
        assert outcome.status is ExecutionStatus.FAILED
        assert outcome.error_category is ErrorCategory.SECURITY


class TestSecrets:
    """Property: a workflow reads only allowlisted secrets, and logs no values."""

    def test_non_allowlisted_secret_is_refused(self):
        with pytest.raises(SecurityError):
            secrets.get_secret("SOME_OTHER_VARIABLE")

    def test_denylisted_secret_is_refused_even_if_allowlisted(self, monkeypatch):
        from backend.config import settings

        monkeypatch.setattr(
            settings, "secret_allowlist", "DATABASE_URL,DEMO_API_TOKEN"
        )
        with pytest.raises(SecurityError) as excinfo:
            secrets.get_secret("DATABASE_URL")
        assert "permanently blocked" in str(excinfo.value)

    def test_allowlisted_secret_resolves(self):
        assert secrets.get_secret("DEMO_API_TOKEN") == "test-token-value-not-real"

    def test_listing_secrets_never_returns_values(self):
        listed = secrets.list_secret_names()
        assert {"name": "DEMO_API_TOKEN", "configured": True} in listed
        for entry in listed:
            assert set(entry) == {"name", "configured"}

    def test_redaction_scrubs_nested_structures(self):
        payload = {
            "headers": {"Authorization": "Bearer test-token-value-not-real"},
            "list": ["prefix test-token-value-not-real suffix"],
            "number": 5,
        }
        scrubbed = secrets.redact(payload, {"test-token-value-not-real"})
        assert "test-token-value-not-real" not in str(scrubbed)
        assert scrubbed["number"] == 5
        assert secrets.REDACTION_PLACEHOLDER in scrubbed["headers"]["Authorization"]

    async def test_secret_values_are_redacted_from_the_execution_log(self):
        """A secret used in a header must not survive into any persisted field."""
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "echo",
                    "type": "json_transform",
                    "config": {
                        "mapping": {"leaked": "token={{ secrets.DEMO_API_TOKEN }}"}
                    },
                },
                {
                    "id": "end",
                    "type": "output",
                    "config": {"value": "{{ nodes.echo.leaked }}"},
                },
            ],
            [
                {"id": "e1", "source": "start", "target": "echo"},
                {"id": "e2", "source": "echo", "target": "end"},
            ],
        )
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.COMPLETED
        serialised = str(outcome.node_records) + str(outcome.output)
        assert "test-token-value-not-real" not in serialised
        assert secrets.REDACTION_PLACEHOLDER in serialised


class TestOutputLimits:
    async def test_oversized_output_is_rejected(self, monkeypatch):
        from backend.config import settings

        monkeypatch.setattr(settings, "max_output_bytes", 200)
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "big",
                    "type": "json_transform",
                    "retry": {"max_attempts": 1},
                    "config": {"mapping": {"blob": "x" * 5000}},
                },
                {"id": "end", "type": "output", "config": {"value": "ok"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "big"},
                {"id": "e2", "source": "big", "target": "end"},
            ],
        )
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.FAILED
        assert "exceeds" in (outcome.error or "")
