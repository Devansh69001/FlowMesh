"""Execution engine: ordering, branching, retries, timeouts, cancellation."""

from __future__ import annotations

import asyncio
import time

import pytest

from backend.engine.executor import WorkflowExecutor, execute_graph
from backend.enums import ErrorCategory, ExecutionStatus
from tests.conftest import linear_graph, make_graph


def statuses(outcome) -> dict[str, str]:
    return {r["node_id"]: r["status"] for r in outcome.node_records}


def attempts(outcome) -> dict[str, int]:
    return {r["node_id"]: r["attempts"] for r in outcome.node_records}


class TestHappyPath:
    async def test_linear_workflow_completes(self):
        outcome = await execute_graph(linear_graph(), {"topic": "orchestration"})
        assert outcome.status is ExecutionStatus.COMPLETED
        assert outcome.error is None
        assert statuses(outcome) == {
            "start": "COMPLETED",
            "model": "COMPLETED",
            "end": "COMPLETED",
        }
        assert isinstance(outcome.output, str)
        assert outcome.duration_ms >= 0

    async def test_output_flows_between_nodes(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "double",
                    "type": "logic",
                    "config": {"expressions": {"doubled": "input['n'] * 2"}},
                },
                {
                    "id": "end",
                    "type": "output",
                    "config": {"mapping": {"result": "{{ nodes.double.doubled }}"}},
                },
            ],
            [
                {"id": "e1", "source": "start", "target": "double"},
                {"id": "e2", "source": "double", "target": "end"},
            ],
        )
        outcome = await execute_graph(graph, {"n": 21})
        assert outcome.output == {"result": 42}

    async def test_independent_nodes_run_in_parallel(self):
        """Two 0.3s nodes with no dependency should finish in well under 0.6s."""
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "a",
                    "type": "llm",
                    "config": {"prompt": "a", "simulate": {"delay_seconds": 0.3}},
                },
                {
                    "id": "b",
                    "type": "llm",
                    "config": {"prompt": "b", "simulate": {"delay_seconds": 0.3}},
                },
                {
                    "id": "end",
                    "type": "output",
                    "config": {
                        "mapping": {
                            "a": "{{ nodes.a.provider }}",
                            "b": "{{ nodes.b.provider }}",
                        }
                    },
                },
            ],
            [
                {"id": "e1", "source": "start", "target": "a"},
                {"id": "e2", "source": "start", "target": "b"},
                {"id": "e3", "source": "a", "target": "end"},
                {"id": "e4", "source": "b", "target": "end"},
            ],
            {"max_parallelism": 4},
        )
        started = time.perf_counter()
        outcome = await execute_graph(graph, {})
        elapsed = time.perf_counter() - started
        assert outcome.status is ExecutionStatus.COMPLETED
        assert elapsed < 0.55, f"nodes appear to have run serially ({elapsed:.2f}s)"

    async def test_parallelism_limit_is_respected(self):
        """With max_parallelism=1 the same two nodes must serialise."""
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "a",
                    "type": "llm",
                    "config": {"prompt": "a", "simulate": {"delay_seconds": 0.2}},
                },
                {
                    "id": "b",
                    "type": "llm",
                    "config": {"prompt": "b", "simulate": {"delay_seconds": 0.2}},
                },
                {"id": "end", "type": "output", "config": {"value": "done"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "a"},
                {"id": "e2", "source": "start", "target": "b"},
                {"id": "e3", "source": "a", "target": "end"},
                {"id": "e4", "source": "b", "target": "end"},
            ],
            {"max_parallelism": 1},
        )
        started = time.perf_counter()
        outcome = await execute_graph(graph, {})
        elapsed = time.perf_counter() - started
        assert outcome.status is ExecutionStatus.COMPLETED
        assert elapsed >= 0.4, f"expected serial execution, took {elapsed:.2f}s"


class TestBranching:
    @pytest.mark.parametrize(
        ("score", "taken", "skipped"),
        [(90, "high", "low"), (10, "low", "high")],
    )
    async def test_condition_skips_the_untaken_branch(self, score, taken, skipped):
        outcome = await execute_graph(_branch_graph(), {"score": score})
        assert outcome.status is ExecutionStatus.COMPLETED
        node_statuses = statuses(outcome)
        assert node_statuses[taken] == "COMPLETED"
        assert node_statuses[skipped] == "SKIPPED"
        assert outcome.output == {"route": taken}

    async def test_skip_propagates_transitively(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "gate",
                    "type": "condition",
                    "config": {
                        "mode": "rules",
                        "rules": [{"left": "{{ input.go }}", "operator": "eq", "right": True}],
                    },
                },
                {"id": "s1", "type": "json_transform", "config": {"mapping": {"v": 1}}},
                {
                    "id": "s2",
                    "type": "json_transform",
                    "config": {"mapping": {"v": "{{ nodes.s1.v }}"}},
                },
                {"id": "other", "type": "output", "config": {"value": "other"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "gate"},
                {"id": "e2", "source": "gate", "target": "s1", "source_handle": "true"},
                {"id": "e3", "source": "s1", "target": "s2"},
                {"id": "e4", "source": "gate", "target": "other", "source_handle": "false"},
            ],
        )
        outcome = await execute_graph(graph, {"go": False})
        node_statuses = statuses(outcome)
        assert node_statuses["s1"] == "SKIPPED"
        # s2 is two hops downstream of the untaken branch and must also skip,
        # not hang waiting for an input that will never arrive.
        assert node_statuses["s2"] == "SKIPPED"
        assert node_statuses["other"] == "COMPLETED"

    async def test_join_after_branch_runs_once(self):
        outcome = await execute_graph(_join_graph(), {"score": 90})
        node_statuses = statuses(outcome)
        assert node_statuses["high"] == "COMPLETED"
        assert node_statuses["low"] == "SKIPPED"
        assert node_statuses["join"] == "COMPLETED"
        assert outcome.status is ExecutionStatus.COMPLETED


class TestRetries:
    async def test_node_retries_then_succeeds(self):
        graph = _flaky_graph(fail_times=2, max_attempts=3, key="retry-success")
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.COMPLETED
        assert attempts(outcome)["flaky"] == 3

    async def test_retries_are_exhausted_then_the_node_fails(self):
        graph = _flaky_graph(fail_times=99, max_attempts=2, key="retry-exhausted")
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.FAILED
        assert attempts(outcome)["flaky"] == 2
        assert outcome.failed_node_id == "flaky"

    async def test_max_attempts_one_means_no_retry(self):
        graph = _flaky_graph(fail_times=1, max_attempts=1, key="no-retry")
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.FAILED
        assert attempts(outcome)["flaky"] == 1

    async def test_non_retryable_category_is_not_retried(self):
        """A security failure is deterministic; retrying it only wastes time.

        The URL is templated so the static validator cannot resolve it -- this
        exercises the *runtime* allowlist check that runs after the template
        is filled in, which is the path an attacker would actually take.
        """
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "blocked",
                    "type": "http_request",
                    "retry": {"max_attempts": 3, "backoff_seconds": 0.01},
                    "config": {"method": "GET", "url": "https://{{ input.host }}/x"},
                },
                {"id": "end", "type": "output", "config": {"value": "x"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "blocked"},
                {"id": "e2", "source": "blocked", "target": "end"},
            ],
        )
        executor = WorkflowExecutor(graph, execution_id="t")
        outcome = await executor.run({"host": "blocked.invalid"})
        assert outcome.status is ExecutionStatus.FAILED
        assert outcome.error_category is ErrorCategory.SECURITY
        assert attempts(outcome)["blocked"] == 1

    async def test_backoff_delay_is_actually_waited(self):
        graph = _flaky_graph(
            fail_times=1, max_attempts=2, key="backoff", backoff_seconds=0.25
        )
        started = time.perf_counter()
        outcome = await execute_graph(graph, {})
        elapsed = time.perf_counter() - started
        assert outcome.status is ExecutionStatus.COMPLETED
        assert elapsed >= 0.2, f"backoff was not observed ({elapsed:.3f}s)"


class TestFailurePropagation:
    async def test_downstream_nodes_do_not_complete_after_a_failure(self):
        graph = _flaky_graph(fail_times=99, max_attempts=1, key="propagate")
        outcome = await execute_graph(graph, {})
        node_statuses = statuses(outcome)
        assert node_statuses["flaky"] == "FAILED"
        assert node_statuses["end"] != "COMPLETED"
        assert outcome.output is None

    async def test_continue_on_error_lets_the_graph_carry_on(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "flaky",
                    "type": "llm",
                    "continue_on_error": True,
                    "retry": {"max_attempts": 1},
                    "config": {
                        "prompt": "x",
                        "simulate": {"fail_times": 99, "key": "continue-on-error"},
                    },
                },
                {
                    "id": "end",
                    "type": "output",
                    "config": {"mapping": {"degraded": True}},
                },
            ],
            [
                {"id": "e1", "source": "start", "target": "flaky"},
                {"id": "e2", "source": "flaky", "target": "end"},
            ],
        )
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.COMPLETED
        assert statuses(outcome)["flaky"] == "FAILED"
        assert statuses(outcome)["end"] == "COMPLETED"
        assert outcome.output == {"degraded": True}

    async def test_error_category_is_recorded_on_the_node(self):
        graph = _flaky_graph(
            fail_times=99, max_attempts=1, key="category", error="provider"
        )
        outcome = await execute_graph(graph, {})
        record = next(r for r in outcome.node_records if r["node_id"] == "flaky")
        assert record["error_category"] == "provider"
        assert "simulated" in record["error"]


class TestTimeouts:
    async def test_node_timeout_aborts_the_node(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "slow",
                    "type": "llm",
                    "timeout_seconds": 0.2,
                    "retry": {"max_attempts": 1},
                    "config": {"prompt": "x", "simulate": {"delay_seconds": 5}},
                },
                {"id": "end", "type": "output", "config": {"value": "x"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "slow"},
                {"id": "e2", "source": "slow", "target": "end"},
            ],
        )
        started = time.perf_counter()
        outcome = await execute_graph(graph, {})
        elapsed = time.perf_counter() - started
        assert outcome.status is ExecutionStatus.FAILED
        assert outcome.error_category is ErrorCategory.TIMEOUT
        assert elapsed < 2.0, "the engine waited for the node instead of timing out"

    async def test_workflow_timeout_stops_the_run(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "slow",
                    "type": "llm",
                    "timeout_seconds": 30,
                    "retry": {"max_attempts": 1},
                    "config": {"prompt": "x", "simulate": {"delay_seconds": 5}},
                },
                {"id": "end", "type": "output", "config": {"value": "x"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "slow"},
                {"id": "e2", "source": "slow", "target": "end"},
            ],
            {"execution_timeout_seconds": 0.4},
        )
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.FAILED
        assert outcome.error_category is ErrorCategory.TIMEOUT
        assert "execution timeout" in (outcome.error or "")


class TestCancellation:
    async def test_cancel_stops_a_running_execution(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "slow",
                    "type": "llm",
                    "timeout_seconds": 30,
                    "config": {"prompt": "x", "simulate": {"delay_seconds": 5}},
                },
                {"id": "end", "type": "output", "config": {"value": "x"}},
            ],
            [
                {"id": "e1", "source": "start", "target": "slow"},
                {"id": "e2", "source": "slow", "target": "end"},
            ],
        )
        executor = WorkflowExecutor(graph, execution_id="cancel-test")
        started = time.perf_counter()
        task = asyncio.create_task(executor.run({}))
        await asyncio.sleep(0.15)
        executor.cancel()
        outcome = await asyncio.wait_for(task, timeout=5)
        elapsed = time.perf_counter() - started

        assert outcome.status is ExecutionStatus.CANCELLED
        assert outcome.error_category is ErrorCategory.CANCELLED
        assert statuses(outcome)["end"] in {"CANCELLED", "QUEUED"}
        # Cancellation must tear down the in-flight node, not wait out its
        # full 5s sleep. This is the regression that matters: a cancel button
        # that takes 5 seconds to act is not a cancel button.
        assert elapsed < 1.5, f"cancel waited for the running node ({elapsed:.2f}s)"

    async def test_cancel_interrupts_retry_backoff(self):
        graph = _flaky_graph(
            fail_times=99, max_attempts=5, key="cancel-backoff", backoff_seconds=2.0
        )
        executor = WorkflowExecutor(graph, execution_id="cancel-backoff")
        task = asyncio.create_task(executor.run({}))
        await asyncio.sleep(0.2)
        executor.cancel()
        outcome = await asyncio.wait_for(task, timeout=3)
        assert outcome.status is ExecutionStatus.CANCELLED


class TestMetrics:
    async def test_metrics_are_computed_from_the_run(self):
        outcome = await execute_graph(linear_graph(), {"topic": "x"})
        metrics = outcome.metrics
        assert metrics["nodes_total"] == 3
        assert metrics["nodes_executed"] == 3
        assert metrics["node_success_rate"] == 1.0
        assert metrics["llm_calls"] == 1
        assert metrics["token_usage"]["total_tokens"] > 0
        # The mock estimates tokens locally; it must say so.
        assert metrics["token_usage"]["reported"] is False

    async def test_invalid_graph_fails_before_executing_anything(self):
        graph = make_graph([{"id": "only", "type": "output"}], [])
        outcome = await execute_graph(graph, {})
        assert outcome.status is ExecutionStatus.FAILED
        assert outcome.error_category is ErrorCategory.VALIDATION
        assert outcome.node_records == []


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _branch_graph():
    return make_graph(
        [
            {"id": "start", "type": "input"},
            {
                "id": "gate",
                "type": "condition",
                "config": {
                    "mode": "rules",
                    "rules": [{"left": "{{ input.score }}", "operator": "gt", "right": 50}],
                },
            },
            {"id": "high", "type": "output", "config": {"mapping": {"route": "high"}}},
            {"id": "low", "type": "output", "config": {"mapping": {"route": "low"}}},
        ],
        [
            {"id": "e1", "source": "start", "target": "gate"},
            {"id": "e2", "source": "gate", "target": "high", "source_handle": "true"},
            {"id": "e3", "source": "gate", "target": "low", "source_handle": "false"},
        ],
    )


def _join_graph():
    return make_graph(
        [
            {"id": "start", "type": "input"},
            {
                "id": "gate",
                "type": "condition",
                "config": {
                    "mode": "rules",
                    "rules": [{"left": "{{ input.score }}", "operator": "gt", "right": 50}],
                },
            },
            {"id": "high", "type": "json_transform", "config": {"mapping": {"lane": "high"}}},
            {"id": "low", "type": "json_transform", "config": {"mapping": {"lane": "low"}}},
            {
                "id": "join",
                "type": "output",
                "config": {"mapping": {"decision": "{{ nodes.gate.branch }}"}},
            },
        ],
        [
            {"id": "e1", "source": "start", "target": "gate"},
            {"id": "e2", "source": "gate", "target": "high", "source_handle": "true"},
            {"id": "e3", "source": "gate", "target": "low", "source_handle": "false"},
            {"id": "e4", "source": "high", "target": "join"},
            {"id": "e5", "source": "low", "target": "join"},
        ],
    )


def _flaky_graph(
    *,
    fail_times: int,
    max_attempts: int,
    key: str,
    error: str = "network",
    backoff_seconds: float = 0.01,
):
    return make_graph(
        [
            {"id": "start", "type": "input"},
            {
                "id": "flaky",
                "type": "llm",
                "retry": {
                    "max_attempts": max_attempts,
                    "backoff_seconds": backoff_seconds,
                    "backoff_multiplier": 1.0,
                },
                "config": {
                    "prompt": "x",
                    "simulate": {"fail_times": fail_times, "error": error, "key": key},
                },
            },
            {"id": "end", "type": "output", "config": {"value": "{{ nodes.flaky.text }}"}},
        ],
        [
            {"id": "e1", "source": "start", "target": "flaky"},
            {"id": "e2", "source": "flaky", "target": "end"},
        ],
    )
