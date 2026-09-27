# FlowMesh Architecture

## Layers

```
┌──────────────────────────────────────────────────────────────┐
│  Next.js editor (TypeScript, Tailwind)                       │
│  canvas · inspector · execution log · dashboard              │
└───────────────────────────┬──────────────────────────────────┘
                            │ REST (JSON)
┌───────────────────────────▼──────────────────────────────────┐
│  FastAPI                                                     │
│  routes_workflows · routes_executions · routes_system        │
└───────────────────────────┬──────────────────────────────────┘
                            │
        ┌───────────────────┼────────────────────┐
        │                   │                    │
┌───────▼────────┐  ┌───────▼────────┐  ┌────────▼─────────┐
│ services/      │  │ engine/        │  │ nodes/           │
│ workflow       │  │ graph  (static)│  │ registry of      │
│ execution      │  │ executor (run) │  │ typed handlers   │
│ metrics        │  │ context        │  │                  │
│ secrets        │  │ templating     │  └────────┬─────────┘
└───────┬────────┘  │ expressions    │           │
        │           └────────────────┘  ┌────────▼─────────┐
┌───────▼────────┐                      │ providers/       │
│ models/ (ORM)  │                      │ openai · ollama  │
│ PostgreSQL     │                      │ mock             │
│ (SQLite in CI) │                      └──────────────────┘
└────────────────┘
```

The dependency arrows only point downward. In particular **the engine has no
database import**: it receives an `ExecutionRecorder` and calls it. That is
what makes the whole engine unit-testable with no I/O, and it is why
`tests/test_engine.py` runs in under two seconds.

## Request flow for a run

```
POST /workflows/{id}/execute
  │
  ├─ load workflow             services/workflow_service
  ├─ validate graph            engine/graph.WorkflowGraphAnalyzer
  │    └─ reject before any node runs if invalid
  ├─ insert Execution (QUEUED) services/execution_service
  │    + one NodeExecution placeholder per node
  ├─ register in the live-run registry (so it can be cancelled)
  ├─ WorkflowExecutor.run()
  │    └─ per node: resolve templates → run → retry/timeout → record
  └─ persist the outcome, return the execution with its log
```

`wait=false` returns the QUEUED execution immediately and runs it as a
background task; the client polls `GET /executions/{id}`.

## The scheduler

The engine is **edge-driven**, not layer-driven. Every edge holds one of
three states:

| state | meaning |
| --- | --- |
| undetermined | the source node has not resolved yet |
| active | data flows along this edge |
| inactive | this edge will never carry data |

A node becomes runnable when **all** of its incoming edges are determined:

* at least one is **active** → run the node with those upstream outputs;
* every one is **inactive** → mark the node `SKIPPED`.

A condition node determines its own outgoing edges by branch: edges on the
taken handle become active, the others inactive. Skips therefore propagate
transitively, which is what makes this behave correctly:

```
          ┌── true ──▶ A ──┐
Condition ┤                ├──▶ Join
          └── false ─▶ B ──┘
```

When the condition takes `true`, `B` is skipped, the `B → Join` edge becomes
inactive, and `Join` fires as soon as `A` lands — instead of deadlocking on a
branch that will never run. A layer-based scheduler has to special-case this;
an edge-driven one gets it for free.

Runnable nodes are dispatched concurrently under a semaphore
(`settings.max_parallelism`). The scheduler waits on the running tasks **and**
the cancel flag together, so a cancel issued mid-node is observed immediately
rather than after that node finishes.

## Node lifecycle

```
QUEUED ──▶ RUNNING ──┬──▶ COMPLETED
                     ├──▶ WAITING ──▶ RUNNING   (retry backoff)
                     ├──▶ FAILED
                     └──▶ CANCELLED

           SKIPPED   (branch not taken; never entered RUNNING)
```

Per attempt, in order:

1. resolve `{{ ... }}` templates against the run state (failures here are
   `transform` errors and are **not** retried — the config is wrong, and it
   will be wrong next time too);
2. `asyncio.wait_for(handler.run(...), timeout=node.effective_timeout)`;
3. enforce the output size cap;
4. record the node, determine its outgoing edges.

On failure the error's `ErrorCategory` decides what happens next: it is
retried only if the category is in `retry.retry_on` **and** the error is
marked retryable. `security` and `validation` failures are never retryable,
by construction.

## Why an AST sandbox instead of a code node

Every visual workflow tool eventually needs computed values. The usual answer
is a "code node" backed by `eval`, which hands workflow authors the whole
interpreter. FlowMesh instead parses expressions with `ast`, walks the tree
itself, and refuses anything not on an allowlist — no attribute access (which
removes the entire `().__class__.__bases__` escape family), no imports, no
calls except to a fixed set of pure helpers, and hard caps on node count,
depth and result size.

The trade-off is real and deliberate: you cannot write a loop. In exchange, a
workflow document — which is user input — cannot reach the host. See
[SECURITY.md](SECURITY.md).

## Data model

```
Workflow 1──n Execution 1──n NodeExecution
```

* `Workflow.graph` — the full `{nodes, edges, settings}` document. `version`
  increments only when the graph actually changes, so renaming a workflow
  does not invalidate the history of which revision ran.
* `Execution.graph_snapshot` — a frozen copy taken at run time, so the log
  stays readable after the workflow is edited.
* `NodeExecution` — one row per node per run: status, attempts, timings, a
  **truncated and secret-redacted** output summary, error, error category,
  token usage and branch taken.

Full node outputs are deliberately not persisted. They can be large, they can
contain customer data, and the summary is what the log actually needs.

## Persistence notes

* JSON columns are `JSONB` on Postgres and plain `JSON` elsewhere, via
  `JSON().with_variant(JSONB, "postgresql")` — the same models run against
  SQLite in CI.
* The engine's recorder writes through its own short-lived sessions (node
  completions are concurrent, and one `AsyncSession` is not safe under
  concurrent use). Reads therefore use `populate_existing=True` so a caller
  that loaded a row before the run started is refreshed rather than handed a
  stale snapshot.
