# FlowMesh Evaluation Report

Generated: `2026-12-29T04:31:06.273969+00:00`

All figures below are measured from the runs in this report. The LLM
provider is the deterministic offline mock, so results are
reproducible; token counts are local estimates, not billing data.

## Summary

| Metric | Value |
| --- | --- |
| Cases run | 12 |
| Cases passed | 12 |
| Cases failed | 0 |
| Case pass rate | 100.0% |
| Workflows executed | 9 |
| Workflow success rate (observed) | 77.8% |
| Node success rate | 94.6% |
| Retry frequency (extra attempts / executed node) | 0.081 |
| Nodes completed / failed / skipped | 35 / 2 / 3 |
| Latency median / p95 / max (ms) | 53 / 1623 / 1623 |

> Several reliability cases are *designed* to fail (timeout, node
> failure, blocked host). The workflow success rate above is therefore
> a description of the suite, not a quality score. The number that
> matters is the case pass rate: did the engine fail in exactly the
> way the case demanded?

## Failure categories observed

| Category | Occurrences |
| --- | --- |
| cancelled | 2 |
| provider | 2 |
| timeout | 2 |

## Reliability cases

| Case | Result | Observed | Notes |
| --- | --- | --- | --- |
| Case: Blocked Host | PASS | `invalid: url_not_allowed` |  |
| Case: Branch Skip | PASS | `COMPLETED` |  |
| Case: Cycle | PASS | `invalid: cycle_detected, reference_not_upstream` |  |
| Case: Invalid Graph | PASS | `invalid: dangling_edge_target, duplicate_node_id, output_has_outgoing_edge` |  |
| Case: Node Failure | PASS | `FAILED` |  |
| Case: Retry Then Succeed | PASS | `COMPLETED` |  |
| Case: Success | PASS | `COMPLETED` |  |
| Case: Timeout | PASS | `FAILED` |  |

## Example workflows

| Case | Result | Observed | Notes |
| --- | --- | --- | --- |
| Document Extraction | PASS | `COMPLETED` |  |
| Lead Enrichment | PASS | `COMPLETED` |  |
| Research Summarizer | PASS | `COMPLETED` |  |
| Support Ticket Classification | PASS | `COMPLETED` |  |
