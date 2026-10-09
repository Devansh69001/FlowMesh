"""Per-node-type behaviour: config validation, execution and error mapping."""

from __future__ import annotations

import pytest

from backend.engine.context import ExecutionContext
from backend.engine.errors import ProviderError, TransformError, WorkflowValidationError
from backend.engine.templating import ReferenceResolver
from backend.nodes import NodeInput, get_handler, list_specs, supported_types
from backend.nodes.llm_node import _parse_json
from backend.nodes.transform_node import validate_against_schema
from backend.schemas.workflow import NodeDefinition, WorkflowGraph


async def run_node(
    node_type: str,
    config: dict,
    *,
    trigger=None,
    upstream=None,
    node_id: str = "n1",
    **node_kwargs,
):
    """Execute one node in isolation with templates resolved, as the engine does."""
    node = NodeDefinition.model_validate(
        {"id": node_id, "type": node_type, "config": config, **node_kwargs}
    )
    context = ExecutionContext(
        execution_id="unit",
        workflow_id="unit",
        graph=WorkflowGraph(nodes=[node], edges=[]),
        trigger_input=trigger or {},
    )
    for source_id, value in (upstream or {}).items():
        context.record_output(source_id, value)
    resolved = context.resolve_config(node)
    handler = get_handler(node_type)
    return await handler.run(node, resolved, NodeInput(upstream=upstream or {}, trigger=trigger), context)


def validate_node(node_type: str, config: dict, **kwargs) -> list[str]:
    node = NodeDefinition.model_validate(
        {"id": "n1", "type": node_type, "config": config, **kwargs}
    )
    return [p["code"] for p in get_handler(node_type).validate_config(node)]


class TestRegistry:
    def test_every_declared_type_has_a_handler(self):
        assert set(supported_types()) == {
            "input",
            "llm",
            "http_request",
            "json_transform",
            "condition",
            "logic",
            "output",
        }

    def test_specs_are_serialisable_for_the_editor(self):
        specs = list_specs()
        assert len(specs) == 7
        for spec in specs:
            dumped = spec.model_dump(mode="json")
            assert dumped["label"]
            assert dumped["description"]
            assert dumped["category"] in {
                "trigger",
                "model",
                "integration",
                "logic",
                "output",
            }

    def test_unknown_type_has_no_handler(self):
        assert get_handler("shell") is None


class TestInputNode:
    async def test_passes_the_payload_through(self):
        result = await run_node("input", {}, trigger={"a": 1})
        assert result.output == {"a": 1}

    async def test_applies_defaults(self):
        result = await run_node(
            "input",
            {"fields": [{"name": "limit", "type": "integer", "default": 5}]},
            trigger={},
        )
        assert result.output["limit"] == 5

    async def test_missing_required_field_fails(self):
        with pytest.raises(WorkflowValidationError) as excinfo:
            await run_node(
                "input",
                {"fields": [{"name": "email", "type": "string", "required": True}]},
                trigger={},
            )
        assert "email" in str(excinfo.value)

    async def test_wrong_type_fails(self):
        with pytest.raises(WorkflowValidationError):
            await run_node(
                "input",
                {"fields": [{"name": "n", "type": "number", "required": True}]},
                trigger={"n": "not a number"},
            )

    async def test_boolean_is_not_accepted_as_a_number(self):
        with pytest.raises(WorkflowValidationError):
            await run_node(
                "input",
                {"fields": [{"name": "n", "type": "number", "required": True}]},
                trigger={"n": True},
            )

    async def test_strict_mode_rejects_undeclared_fields(self):
        with pytest.raises(WorkflowValidationError):
            await run_node(
                "input",
                {"fields": [{"name": "a", "type": "string"}], "strict": True},
                trigger={"a": "x", "sneaky": 1},
            )

    def test_unsupported_field_type_is_a_config_error(self):
        assert "invalid_config" in validate_node(
            "input", {"fields": [{"name": "a", "type": "datetime"}]}
        )


class TestLLMNode:
    async def test_text_response(self):
        result = await run_node("llm", {"prompt": "Summarise this text please"})
        assert result.output["provider"] == "mock"
        assert isinstance(result.output["text"], str)
        assert result.token_usage["total_tokens"] > 0

    async def test_json_response_is_parsed_and_flattened(self):
        result = await run_node(
            "llm",
            {
                "prompt": "classify",
                "response_format": "json",
                "json_keys": ["category", "confidence"],
            },
        )
        assert "json" in result.output
        # flattened for convenient downstream references
        assert result.output["category"] == result.output["json"]["category"]

    async def test_missing_required_json_key_is_a_provider_error(self):
        with pytest.raises(ProviderError) as excinfo:
            await run_node(
                "llm",
                {
                    "prompt": "x",
                    "response_format": "json",
                    "json_keys": ["definitely_absent"],
                    "mock_response": {"something_else": 1},
                },
            )
        assert "definitely_absent" in str(excinfo.value)

    async def test_scripted_mock_response_is_used_verbatim(self):
        result = await run_node(
            "llm",
            {
                "prompt": "x",
                "response_format": "json",
                "mock_response": {"category": "billing", "confidence": 0.9},
            },
        )
        assert result.output["json"] == {"category": "billing", "confidence": 0.9}

    def test_prompt_is_required(self):
        assert "missing_config" in validate_node("llm", {})

    def test_unknown_provider_is_rejected(self):
        assert "invalid_provider" in validate_node(
            "llm", {"prompt": "x", "provider": "acme-ai"}
        )

    def test_out_of_range_parameters_are_rejected(self):
        assert "invalid_config" in validate_node(
            "llm", {"prompt": "x", "temperature": 9}
        )
        assert "invalid_config" in validate_node(
            "llm", {"prompt": "x", "max_tokens": 0}
        )

    @pytest.mark.parametrize(
        "raw",
        [
            '{"a": 1}',
            '```json\n{"a": 1}\n```',
            'Sure! Here you go:\n{"a": 1}',
            '```\n{"a": 1}\n```',
        ],
    )
    def test_json_parsing_tolerates_common_model_wrapping(self, raw):
        assert _parse_json(raw, "mock") == {"a": 1}

    def test_unparseable_json_raises_a_retryable_provider_error(self):
        with pytest.raises(ProviderError) as excinfo:
            _parse_json("this is not json at all", "mock")
        assert excinfo.value.retryable is True


class TestTransformNode:
    async def test_mapping_reshapes_the_payload(self):
        result = await run_node(
            "json_transform",
            {"mapping": {"name": "{{ input.first }} {{ input.last }}"}},
            trigger={"first": "Ada", "last": "Lovelace"},
        )
        assert result.output == {"name": "Ada Lovelace"}

    async def test_pick_omit_rename_and_defaults(self):
        result = await run_node(
            "json_transform",
            {
                "mapping": {"a": 1, "b": 2, "c": 3, "d": None},
                "omit": ["c"],
                "rename": {"b": "beta"},
                "defaults": {"d": "filled"},
            },
        )
        assert result.output == {"a": 1, "beta": 2, "d": "filled"}

    async def test_schema_failure_can_fail_the_node(self):
        with pytest.raises(TransformError) as excinfo:
            await run_node(
                "json_transform",
                {
                    "mapping": {"amount": "not a number"},
                    "schema": {"amount": {"type": "number", "required": True}},
                    "on_invalid": "fail",
                },
            )
        assert "amount" in str(excinfo.value)

    async def test_schema_failure_can_annotate_instead(self):
        result = await run_node(
            "json_transform",
            {
                "mapping": {"amount": "not a number"},
                "schema": {"amount": {"type": "number", "required": True}},
                "on_invalid": "annotate",
            },
        )
        assert result.output["_valid"] is False
        assert result.output["_errors"]

    def test_empty_transform_is_a_config_error(self):
        assert "empty_transform" in validate_node("json_transform", {})

    def test_schema_validation_rules(self):
        schema = {
            "name": {"type": "string", "required": True, "min_length": 2},
            "age": {"type": "integer", "min": 0, "max": 130},
            "tier": {"type": "string", "enum": ["free", "pro"]},
        }
        assert validate_against_schema(
            {"name": "Ada", "age": 36, "tier": "pro"}, schema
        ) == []
        errors = validate_against_schema(
            {"name": "A", "age": 200, "tier": "enterprise"}, schema
        )
        assert len(errors) == 3

    def test_missing_optional_field_is_not_an_error(self):
        assert validate_against_schema({}, {"x": {"type": "string"}}) == []


class TestConditionNode:
    @pytest.mark.parametrize(
        ("operator", "left", "right", "expected"),
        [
            ("eq", "Billing", "billing", True),
            ("ne", "a", "b", True),
            ("gt", 10, 5, True),
            ("gte", 5, 5, True),
            ("lt", 1, 2, True),
            ("lte", 3, 2, False),
            ("contains", "hello world", "WORLD", True),
            ("not_contains", ["a", "b"], "c", True),
            ("starts_with", "flowmesh", "flow", True),
            ("ends_with", "flowmesh", "mesh", True),
            ("in", "b", ["a", "b"], True),
            ("not_in", "z", ["a", "b"], True),
            ("matches", "INV-2291", r"^INV-\d+$", True),
        ],
    )
    async def test_operators(self, operator, left, right, expected):
        result = await run_node(
            "condition",
            {
                "mode": "rules",
                "rules": [{"left": left, "operator": operator, "right": right}],
            },
        )
        assert result.output["result"] is expected
        assert result.branch == ("true" if expected else "false")

    @pytest.mark.parametrize(
        ("operator", "value", "expected"),
        [
            ("is_empty", "", True),
            ("is_empty", [], True),
            ("is_empty", None, True),
            ("is_not_empty", "x", True),
        ],
    )
    async def test_unary_operators(self, operator, value, expected):
        result = await run_node(
            "condition",
            {"mode": "rules", "rules": [{"left": value, "operator": operator}]},
        )
        assert result.output["result"] is expected

    async def test_match_all_versus_any(self):
        rules = [
            {"left": 1, "operator": "eq", "right": 1},
            {"left": 1, "operator": "eq", "right": 2},
        ]
        all_result = await run_node(
            "condition", {"mode": "rules", "match": "all", "rules": rules}
        )
        any_result = await run_node(
            "condition", {"mode": "rules", "match": "any", "rules": rules}
        )
        assert all_result.output["result"] is False
        assert any_result.output["result"] is True

    async def test_expression_mode(self):
        result = await run_node(
            "condition",
            {"mode": "expression", "expression": "input['score'] > 0.5"},
            trigger={"score": 0.9},
        )
        assert result.branch == "true"

    def test_unknown_operator_is_rejected(self):
        assert "invalid_operator" in validate_node(
            "condition",
            {"mode": "rules", "rules": [{"left": 1, "operator": "approximately", "right": 1}]},
        )

    def test_empty_rules_are_rejected(self):
        assert "missing_config" in validate_node(
            "condition", {"mode": "rules", "rules": []}
        )

    def test_dangerous_expression_is_rejected_at_validation_time(self):
        assert "invalid_expression" in validate_node(
            "condition", {"mode": "expression", "expression": "open('x')"}
        )


class TestLogicNode:
    async def test_expressions_build_on_each_other(self):
        result = await run_node(
            "logic",
            {
                "expressions": {
                    "subtotal": "input['price'] * input['qty']",
                    "tax": "round(subtotal * 0.2, 2)",
                    "total": "subtotal + tax",
                }
            },
            trigger={"price": 10, "qty": 3},
        )
        assert result.output == {"subtotal": 30, "tax": 6.0, "total": 36.0}

    async def test_single_expression_returns_result(self):
        result = await run_node(
            "logic", {"expression": "len(input['items'])"}, trigger={"items": [1, 2]}
        )
        assert result.output == {"result": 2}

    async def test_expression_order_does_not_depend_on_key_order(self):
        """Evaluation order must come from the dependencies, not dict order.

        PostgreSQL stores JSONB object keys sorted by length then bytes, so a
        workflow saved with a sensible author order comes back reordered. Here
        the dependents are deliberately listed *before* what they depend on.
        """
        result = await run_node(
            "logic",
            {
                "expressions": {
                    "total": "subtotal + tax",       # depends on both below
                    "tax": "round(subtotal * 0.2, 2)",
                    "subtotal": "input['price'] * input['qty']",
                }
            },
            trigger={"price": 10, "qty": 3},
        )
        assert result.output == {"subtotal": 30, "tax": 6.0, "total": 36.0}

    async def test_jsonb_key_ordering_is_survivable(self):
        """The exact shape that failed on Postgres: JSONB sorts 'score' first."""
        config = {
            "expressions": {
                "score": "severity_weight + plan_weight",
                "plan_weight": "25",
                "severity_weight": "70",
            }
        }
        result = await run_node("logic", config, trigger={})
        assert result.output["score"] == 95

    async def test_circular_expressions_are_rejected(self):
        from backend.engine.errors import NodeConfigurationError

        with pytest.raises(NodeConfigurationError) as excinfo:
            await run_node(
                "logic",
                {"expressions": {"a": "b + 1", "b": "a + 1"}},
                trigger={},
            )
        assert "cycle" in str(excinfo.value)

    def test_missing_expressions_is_a_config_error(self):
        assert "missing_config" in validate_node("logic", {})

    def test_dangerous_expression_is_rejected_at_validation_time(self):
        assert "invalid_expression" in validate_node(
            "logic", {"expressions": {"x": "__import__('os')"}}
        )


class TestOutputNode:
    async def test_mapping_shapes_the_result(self):
        result = await run_node(
            "output",
            {"mapping": {"status": "ok", "id": "{{ input.id }}"}},
            trigger={"id": "abc"},
        )
        assert result.output == {"status": "ok", "id": "abc"}

    async def test_label_wraps_the_payload(self):
        result = await run_node(
            "output", {"label": "accepted", "value": "done"}
        )
        assert result.output == {"label": "accepted", "payload": "done"}

    async def test_bare_output_passes_upstream_through(self):
        result = await run_node("output", {}, upstream={"prev": {"a": 1}})
        assert result.output == {"a": 1}


class TestHTTPNodeValidation:
    def test_url_is_required(self):
        assert "missing_config" in validate_node("http_request", {})

    def test_blocked_host_is_caught_at_validation_time(self):
        assert "url_not_allowed" in validate_node(
            "http_request", {"url": "https://evil.example.com/x"}
        )

    def test_invalid_method_is_rejected(self):
        assert "invalid_method" in validate_node(
            "http_request", {"url": "https://httpbin.org/get", "method": "TRACE"}
        )

    def test_hardcoded_credential_is_flagged_as_a_warning(self):
        codes = validate_node(
            "http_request",
            {
                "url": "https://httpbin.org/get",
                "headers": {"Authorization": "Bearer sk-live-abcdefghijklmnop"},
            },
        )
        assert "inline_credential" in codes

    def test_templated_secret_header_is_not_flagged(self):
        codes = validate_node(
            "http_request",
            {
                "url": "https://httpbin.org/get",
                "headers": {"Authorization": "Bearer {{ secrets.DEMO_API_TOKEN }}"},
            },
        )
        assert "inline_credential" not in codes


class TestTemplating:
    def test_whole_string_reference_preserves_type(self):
        resolver = ReferenceResolver(
            trigger_input={"n": 42, "obj": {"a": 1}}, node_outputs={}
        )
        assert resolver.resolve("{{ input.n }}") == 42
        assert resolver.resolve("{{ input.obj }}") == {"a": 1}

    def test_interpolation_produces_a_string(self):
        resolver = ReferenceResolver(trigger_input={"n": 42}, node_outputs={})
        assert resolver.resolve("value: {{ input.n }}!") == "value: 42!"

    def test_node_output_shorthand(self):
        resolver = ReferenceResolver(
            trigger_input={}, node_outputs={"a": {"text": "hi"}}
        )
        assert resolver.resolve("{{ nodes.a.output.text }}") == "hi"
        assert resolver.resolve("{{ nodes.a.text }}") == "hi"

    def test_list_index_access(self):
        resolver = ReferenceResolver(
            trigger_input={"items": [{"v": 1}, {"v": 2}]}, node_outputs={}
        )
        assert resolver.resolve("{{ input.items[1].v }}") == 2

    def test_missing_key_raises_with_a_helpful_message(self):
        resolver = ReferenceResolver(trigger_input={"a": 1}, node_outputs={})
        with pytest.raises(TransformError) as excinfo:
            resolver.resolve("{{ input.nope }}")
        assert "available" in str(excinfo.value)

    def test_unknown_root_is_rejected(self):
        resolver = ReferenceResolver(trigger_input={}, node_outputs={})
        with pytest.raises(TransformError):
            resolver.resolve("{{ environ.PATH }}")

    def test_inline_expression(self):
        resolver = ReferenceResolver(trigger_input={"n": 4}, node_outputs={})
        assert resolver.resolve("{{= input['n'] * 2 }}") == 8

    def test_nested_structures_are_resolved(self):
        resolver = ReferenceResolver(trigger_input={"n": 1}, node_outputs={})
        resolved = resolver.resolve({"a": ["{{ input.n }}", {"b": "{{ input.n }}"}]})
        assert resolved == {"a": [1, {"b": 1}]}
