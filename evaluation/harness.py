"""Evaluation harness.

Runs two suites against the engine and reports what actually happened:

**Reliability cases** (``workflows/tests/*.json``) each declare an
``expect`` block -- a status, a failure category, a per-node attempt count, a
set of validation codes.  The harness asserts the engine produced exactly
that.  A case that is *supposed* to fail counts as a pass when it fails in
the declared way; that is the point of the suite.

**Example workflows** (``workflows/*.json``) are executed with their own
``sample_input`` to confirm the shipped examples still run end to end.

Every number in the report is measured from these runs.  Nothing is
hard-coded, and a suite with no data reports ``null`` rather than a
flattering zero.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.engine.executor import WorkflowExecutor
from backend.engine.graph import validate_graph
from backend.enums import ExecutionStatus
from backend.providers.mock import MockProvider
from backend.schemas.workflow import WorkflowGraph

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = ROOT / "workflows"
CASE_DIR = WORKFLOW_DIR / "tests"
RESULTS_DIR = ROOT / "evaluation" / "results"


@dataclass
class CaseResult:
    slug: str
    name: str
    suite: str
    passed: bool
    expected: dict[str, Any]
    observed: dict[str, Any]
    duration_ms: int
    failure_reason: str | None = None
    node_records: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "name": self.name,
            "suite": self.suite,
            "passed": self.passed,
            "expected": self.expected,
            "observed": self.observed,
            "duration_ms": self.duration_ms,
            "failure_reason": self.failure_reason,
        }


# --------------------------------------------------------------------------
# Case execution
# --------------------------------------------------------------------------
async def run_reliability_case(path: Path) -> CaseResult:
    document = json.loads(path.read_text(encoding="utf-8"))
    slug = path.stem
    expect: dict[str, Any] = document.get("expect", {})
    started = time.perf_counter()

    # Fixtures that script failures use per-case keys; reset so a rerun in the
    # same process behaves identically to a cold run.
    MockProvider.reset_counters()

    try:
        graph = WorkflowGraph.model_validate(document["graph"])
    except Exception as exc:
        observed = {"schema_error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        passed = expect.get("valid") is False
        return CaseResult(
            slug=slug,
            name=document.get("name", slug),
            suite="reliability",
            passed=passed,
            expected=expect,
            observed=observed,
            duration_ms=int((time.perf_counter() - started) * 1000),
            failure_reason=None if passed else "graph was rejected by the schema",
        )

    validation = validate_graph(graph)
    observed: dict[str, Any] = {
        "valid": validation.valid,
        "validation_codes": sorted({i.code for i in validation.errors}),
        "warning_codes": sorted({i.code for i in validation.warnings}),
    }

    # -- cases that must be rejected before execution --------------------
    if expect.get("valid") is False:
        passed = not validation.valid
        reason = None if passed else "expected validation to fail, but it passed"
        expected_codes = set(expect.get("codes", []))
        if passed and expected_codes:
            found = set(observed["validation_codes"])
            missing = expected_codes - found
            if missing:
                passed = False
                reason = f"missing expected validation code(s): {sorted(missing)}"
        return CaseResult(
            slug=slug,
            name=document.get("name", slug),
            suite="reliability",
            passed=passed,
            expected=expect,
            observed=observed,
            duration_ms=int((time.perf_counter() - started) * 1000),
            failure_reason=reason,
        )

    if not validation.valid:
        return CaseResult(
            slug=slug,
            name=document.get("name", slug),
            suite="reliability",
            passed=False,
            expected=expect,
            observed=observed,
            duration_ms=int((time.perf_counter() - started) * 1000),
            failure_reason=(
                "graph failed validation: " + ", ".join(observed["validation_codes"])
            ),
        )

    # -- cases that must execute ------------------------------------------
    executor = WorkflowExecutor(graph, execution_id=f"eval-{slug}")
    outcome = await executor.run(document.get("input"))

    by_node = {r["node_id"]: r for r in outcome.node_records}
    observed.update(
        {
            "status": str(outcome.status),
            "error_category": (
                str(outcome.error_category) if outcome.error_category else None
            ),
            "failed_node_id": outcome.failed_node_id,
            "error": outcome.error,
            "duration_ms": outcome.duration_ms,
            "node_attempts": {k: v["attempts"] for k, v in by_node.items()},
            "node_status": {k: v["status"] for k, v in by_node.items()},
            "metrics": outcome.metrics,
            "output": outcome.output,
        }
    )

    reasons: list[str] = []
    if "status" in expect and observed["status"] != expect["status"]:
        reasons.append(f"status {observed['status']} != expected {expect['status']}")
    if (
        "error_category" in expect
        and observed["error_category"] != expect["error_category"]
    ):
        reasons.append(
            f"error_category {observed['error_category']} != "
            f"expected {expect['error_category']}"
        )
    if "failed_node_id" in expect and observed["failed_node_id"] != expect["failed_node_id"]:
        reasons.append(
            f"failed_node_id {observed['failed_node_id']} != "
            f"expected {expect['failed_node_id']}"
        )
    for node_id, attempts in (expect.get("node_attempts") or {}).items():
        actual = observed["node_attempts"].get(node_id)
        if actual != attempts:
            reasons.append(f"node '{node_id}' made {actual} attempt(s), expected {attempts}")
    for node_id, node_status in (expect.get("node_status") or {}).items():
        actual = observed["node_status"].get(node_id)
        if actual != node_status:
            reasons.append(f"node '{node_id}' is {actual}, expected {node_status}")

    return CaseResult(
        slug=slug,
        name=document.get("name", slug),
        suite="reliability",
        passed=not reasons,
        expected=expect,
        observed=observed,
        duration_ms=int((time.perf_counter() - started) * 1000),
        failure_reason="; ".join(reasons) or None,
        node_records=outcome.node_records,
    )


async def run_example_workflow(path: Path) -> CaseResult:
    document = json.loads(path.read_text(encoding="utf-8"))
    slug = path.stem
    started = time.perf_counter()
    MockProvider.reset_counters()

    graph = WorkflowGraph.model_validate(document["graph"])
    validation = validate_graph(graph)
    if not validation.valid:
        return CaseResult(
            slug=slug,
            name=document.get("name", slug),
            suite="examples",
            passed=False,
            expected={"status": "COMPLETED"},
            observed={
                "valid": False,
                "validation_codes": sorted({i.code for i in validation.errors}),
            },
            duration_ms=int((time.perf_counter() - started) * 1000),
            failure_reason="example workflow failed validation",
        )

    sample_input = _sample_input(graph)
    executor = WorkflowExecutor(graph, execution_id=f"eval-{slug}")
    outcome = await executor.run(sample_input)

    passed = outcome.status is ExecutionStatus.COMPLETED
    by_node = {r["node_id"]: r for r in outcome.node_records}
    return CaseResult(
        slug=slug,
        name=document.get("name", slug),
        suite="examples",
        passed=passed,
        expected={"status": "COMPLETED"},
        observed={
            "valid": True,
            "warning_codes": sorted({i.code for i in validation.warnings}),
            "status": str(outcome.status),
            "error": outcome.error,
            "error_category": (
                str(outcome.error_category) if outcome.error_category else None
            ),
            "duration_ms": outcome.duration_ms,
            "node_status": {k: v["status"] for k, v in by_node.items()},
            "node_attempts": {k: v["attempts"] for k, v in by_node.items()},
            "metrics": outcome.metrics,
            "output": outcome.output,
        },
        duration_ms=int((time.perf_counter() - started) * 1000),
        failure_reason=None if passed else (outcome.error or "run did not complete"),
        node_records=outcome.node_records,
    )


def _sample_input(graph: WorkflowGraph) -> Any:
    for node in graph.nodes:
        if str(node.type) == "input":
            return node.config.get("sample_input") or {}
    return {}


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------
def aggregate(results: list[CaseResult]) -> dict[str, Any]:
    executed = [r for r in results if "status" in r.observed]
    statuses = [r.observed["status"] for r in executed]

    node_completed = node_failed = node_skipped = node_cancelled = 0
    total_attempts = 0
    nodes_with_retries = 0
    latencies: list[int] = []
    failure_categories: dict[str, int] = {}

    for result in executed:
        latencies.append(int(result.observed.get("duration_ms") or 0))
        category = result.observed.get("error_category")
        if category:
            failure_categories[category] = failure_categories.get(category, 0) + 1
        for record in result.node_records:
            status = record["status"]
            attempts = record["attempts"]
            total_attempts += attempts
            if attempts > 1:
                nodes_with_retries += 1
            if status == "COMPLETED":
                node_completed += 1
            elif status == "FAILED":
                node_failed += 1
            elif status == "SKIPPED":
                node_skipped += 1
            elif status == "CANCELLED":
                node_cancelled += 1
            node_category = record.get("error_category")
            if node_category:
                failure_categories[node_category] = (
                    failure_categories.get(node_category, 0) + 1
                )

    node_executed = node_completed + node_failed
    latencies_sorted = sorted(latencies)

    return {
        "cases_total": len(results),
        "cases_passed": sum(1 for r in results if r.passed),
        "cases_failed": sum(1 for r in results if not r.passed),
        "case_pass_rate": (
            sum(1 for r in results if r.passed) / len(results) if results else None
        ),
        "workflows_executed": len(executed),
        "workflow_completed": statuses.count("COMPLETED"),
        "workflow_failed": statuses.count("FAILED"),
        "workflow_cancelled": statuses.count("CANCELLED"),
        # Note: several cases fail *by design*, so this is the observed rate
        # across the suite, not a quality score.
        "workflow_success_rate": (
            statuses.count("COMPLETED") / len(statuses) if statuses else None
        ),
        "nodes_completed": node_completed,
        "nodes_failed": node_failed,
        "nodes_skipped": node_skipped,
        "nodes_cancelled": node_cancelled,
        "node_success_rate": (
            node_completed / node_executed if node_executed else None
        ),
        "total_attempts": total_attempts,
        "nodes_with_retries": nodes_with_retries,
        "retry_frequency": (
            (total_attempts - node_executed) / node_executed if node_executed else None
        ),
        "latency_ms": {
            "min": latencies_sorted[0] if latencies_sorted else None,
            "median": (
                int(statistics.median(latencies_sorted)) if latencies_sorted else None
            ),
            "p95": _percentile(latencies_sorted, 0.95),
            "max": latencies_sorted[-1] if latencies_sorted else None,
        },
        "failure_categories": failure_categories,
    }


def _percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    rank = max(1, min(len(values), round(fraction * len(values))))
    return values[rank - 1]


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
async def run_all(*, include_examples: bool = True) -> dict[str, Any]:
    results: list[CaseResult] = []

    for path in sorted(CASE_DIR.glob("*.json")):
        results.append(await run_reliability_case(path))

    if include_examples:
        for path in sorted(WORKFLOW_DIR.glob("*.json")):
            results.append(await run_example_workflow(path))

    reliability = [r for r in results if r.suite == "reliability"]
    examples = [r for r in results if r.suite == "examples"]

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "summary": aggregate(results),
        "reliability": {
            "cases": [r.to_dict() for r in reliability],
            "summary": aggregate(reliability),
        },
        "examples": {
            "cases": [r.to_dict() for r in examples],
            "summary": aggregate(examples),
        },
    }


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# FlowMesh Evaluation Report",
        "",
        f"Generated: `{report['generated_at']}`",
        "",
        "All figures below are measured from the runs in this report. The LLM",
        "provider is the deterministic offline mock, so results are",
        "reproducible; token counts are local estimates, not billing data.",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Cases run | {summary['cases_total']} |",
        f"| Cases passed | {summary['cases_passed']} |",
        f"| Cases failed | {summary['cases_failed']} |",
        f"| Case pass rate | {_pct(summary['case_pass_rate'])} |",
        f"| Workflows executed | {summary['workflows_executed']} |",
        f"| Workflow success rate (observed) | {_pct(summary['workflow_success_rate'])} |",
        f"| Node success rate | {_pct(summary['node_success_rate'])} |",
        f"| Retry frequency (extra attempts / executed node) | {_num(summary['retry_frequency'])} |",
        f"| Nodes completed / failed / skipped | {summary['nodes_completed']} / {summary['nodes_failed']} / {summary['nodes_skipped']} |",
        f"| Latency median / p95 / max (ms) | {summary['latency_ms']['median']} / {summary['latency_ms']['p95']} / {summary['latency_ms']['max']} |",
        "",
        "> Several reliability cases are *designed* to fail (timeout, node",
        "> failure, blocked host). The workflow success rate above is therefore",
        "> a description of the suite, not a quality score. The number that",
        "> matters is the case pass rate: did the engine fail in exactly the",
        "> way the case demanded?",
        "",
        "## Failure categories observed",
        "",
    ]

    categories = summary["failure_categories"]
    if categories:
        lines += ["| Category | Occurrences |", "| --- | --- |"]
        lines += [f"| {k} | {v} |" for k, v in sorted(categories.items())]
    else:
        lines.append("_No failures recorded._")

    for suite_key, title in (("reliability", "Reliability cases"), ("examples", "Example workflows")):
        suite = report[suite_key]
        lines += ["", f"## {title}", "", "| Case | Result | Observed | Notes |", "| --- | --- | --- | --- |"]
        for case in suite["cases"]:
            observed = case["observed"]
            detail = observed.get("status") or (
                "invalid: " + ", ".join(observed.get("validation_codes", []))
                if observed.get("valid") is False
                else "n/a"
            )
            note = case["failure_reason"] or ""
            mark = "PASS" if case["passed"] else "FAIL"
            lines.append(f"| {case['name']} | {mark} | `{detail}` | {note} |")

    return "\n".join(lines) + "\n"


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


async def main() -> int:
    report = await run_all()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "latest.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    (RESULTS_DIR / "latest.md").write_text(render_markdown(report), encoding="utf-8")

    summary = report["summary"]
    print(render_markdown(report))
    print(f"Wrote {RESULTS_DIR / 'latest.json'}")
    return 0 if summary["cases_failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
