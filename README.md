# FlowMesh

**Visual AI workflow & agent orchestration platform.** Connect LLMs, HTTP
APIs, data transforms, conditions and sandboxed logic into reusable
workflows — then run them, watch every node, and see what actually happened.

Workflows are JSON graphs. A dependency-ordered engine executes them with
per-node timeouts, configurable retries, branch skipping, cancellation and
persisted execution state. There is no `eval` anywhere in it.

```
Trigger → Node → Node → Condition ─┬─ true ──→ Node ─┐
                                   └─ false ─→ Node ─┴─→ Output
```

![FlowMesh dashboard](docs/images/dashboard.jpg)

---

## The problem

Wiring an LLM into real work is rarely one model call. It is: take a payload,
enrich it from an API, ask a model for structure, validate that structure,
branch on the answer, and emit something a downstream system can consume —
with retries, timeouts and an audit trail, because models are stochastic and
networks fail.

Writing that as a script gets you there once. What you do not get is a shape
anyone else can read, a way to change the prompt without a deploy, or any
answer to "why did last Tuesday's run fail?".

FlowMesh makes the graph the artifact: a validated JSON document, editable on
a canvas, executed by an engine that records every node's status, timing,
attempt count, output summary and error category.

**The hard part is not the canvas — it is executing a user-authored document
safely.** That document is untrusted input that the server runs. Most of the
engineering here is in the boundaries: an AST sandbox instead of `eval`, an
IP-level SSRF guard on outbound HTTP, an allowlist on secret access, and
redaction before anything is persisted.

---

## Quickstart

Runs with no database server, no API key and no network:

```bash
pip install -r requirements-dev.txt
cp .env.example .env
python -m scripts.seed_examples          # load the four example workflows
uvicorn backend.main:app --reload --port 8000
```

```bash
cd frontend && npm install && npm run dev
```

Open <http://localhost:3000>. On **Windows with Postgres**, start the API with
`python -m backend` instead of plain `uvicorn` — see
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#running-against-postgres-on-windows).

Or with Docker:

```bash
cp .env.example .env && docker compose up --build
```

No API key needed: the default provider is a deterministic offline simulator
(`LLM_PROVIDER=mock`). Point `LLM_PROVIDER` at `openai` or `ollama` when you
want real inference.

The API is unauthenticated by default, which suits local development. Before
exposing it anywhere, set `API_KEYS` — production refuses to start without
it. See [docs/SECURITY.md](docs/SECURITY.md#0-authentication).

---

## Architecture

```
┌────────────────────────────────────────────────────────────┐
│  Next.js 16 · TypeScript · Tailwind                        │
│  canvas editor · inspector · execution log · dashboard     │
└──────────────────────────┬─────────────────────────────────┘
                           │ REST
┌──────────────────────────▼─────────────────────────────────┐
│  FastAPI · Pydantic v2                                     │
└──────────────────────────┬─────────────────────────────────┘
        ┌──────────────────┼────────────────────┐
┌───────▼───────┐  ┌───────▼────────┐  ┌────────▼─────────┐
│ services/     │  │ engine/        │  │ nodes/           │
│ workflow      │  │ graph  static  │  │ closed registry  │
│ execution     │  │ executor  run  │  │ of 7 handlers    │
│ metrics       │  │ context        │  └────────┬─────────┘
│ secrets       │  │ templating     │           │
└───────┬───────┘  │ expressions ⚠  │  ┌────────▼─────────┐
        │          └────────────────┘  │ providers/       │
┌───────▼───────┐                      │ openai · ollama  │
│ models/ ORM   │                      │ mock             │
│ PostgreSQL    │                      └──────────────────┘
│ SQLite in CI  │
└───────────────┘
```

Dependencies only point downward. **The engine never imports the database** —
it calls an injected `ExecutionRecorder`. That is why the entire engine test
suite runs with zero I/O.

Full detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Workflow model

```json
{
  "nodes": [
    {
      "id": "classify",
      "type": "llm",
      "name": "Classify",
      "position": { "x": 340, "y": 300 },
      "timeout_seconds": 45,
      "continue_on_error": false,
      "retry": {
        "max_attempts": 3,
        "backoff_seconds": 0.5,
        "backoff_multiplier": 2.0,
        "retry_on": ["provider", "network", "timeout"]
      },
      "config": {
        "system_prompt": "You are a support triage classifier.",
        "prompt": "Ticket {{ input.ticket_id }}\n\n{{ input.body }}",
        "response_format": "json",
        "json_keys": ["category", "severity", "confidence"]
      }
    }
  ],
  "edges": [
    { "id": "e4", "source": "route", "target": "escalation",
      "source_handle": "true", "label": "escalate" }
  ],
  "settings": {
    "max_parallelism": 4,
    "execution_timeout_seconds": 120,
    "fail_fast": true,
    "allow_cycles": false
  }
}
```

Validation rejects: unknown node types, malformed or duplicate node ids,
edges pointing at nothing, self-loops, cycles, a missing or duplicated input
node, an output node with outgoing edges, bad condition handles, and
references to nodes that are not upstream. Warnings (orphan nodes,
unreachable nodes, an unconnected condition branch, a hard-coded credential
in a header) do not block saving — an in-progress graph is a normal thing to
want to keep.

---

## Node types

| Type | Purpose |
| --- | --- |
| `input` | Trigger payload, optionally schema-checked |
| `llm` | Model call via a vendor-neutral provider |
| `http_request` | Allowlisted outbound HTTP with an SSRF guard |
| `json_transform` | Declarative reshape + schema validation |
| `condition` | Branch on rules or a sandboxed expression |
| `logic` | Computed fields via the AST sandbox |
| `output` | Final result payload |

Values flow with `{{ input.field }}`, `{{ nodes.id.output.field }}`,
`{{ secrets.NAME }}` and `{{= expression }}`. Full reference:
[docs/NODE_TYPES.md](docs/NODE_TYPES.md).

---

## Execution engine

### Edge-driven scheduling

Every edge is *undetermined*, *active* or *inactive*. A node runs when all of
its incoming edges are determined and at least one is active; if all are
inactive it is `SKIPPED`. A condition marks the edges on its taken handle
active and the rest inactive, so skips propagate transitively.

This is what makes a diamond work:

```
          ┌── true ──▶ Escalation ──┐
Condition ┤                         ├──▶ Audit output
          └── false ─▶ Standard  ───┘
```

The join fires as soon as the taken side lands, instead of deadlocking on a
branch that will never run. A layer-based scheduler needs a special case for
this; an edge-driven one does not.

Runnable nodes execute concurrently under a semaphore. The scheduler waits on
the in-flight nodes **and** the cancel flag together, so a cancel is observed
mid-node rather than after it finishes.

### States

```
QUEUED → RUNNING ─┬→ COMPLETED
                  ├→ WAITING → RUNNING     (retry backoff)
                  ├→ FAILED
                  └→ CANCELLED
         SKIPPED   (branch not taken — not a failure)
```

Runs: `QUEUED · RUNNING · WAITING · COMPLETED · FAILED · CANCELLED`.

---

## Failure handling

Every error carries an `ErrorCategory` — `validation`, `timeout`, `network`,
`provider`, `security`, `configuration`, `transform`, `cancelled`,
`internal` — so retry policy and dashboard aggregation never depend on
string-matching a message.

| Concern | Behaviour |
| --- | --- |
| Timeouts | Per node (`timeout_seconds`) and per run (`execution_timeout_seconds`) |
| Retries | Per node, exponential backoff, only for categories in `retry_on` |
| Non-retryable | `security` and `validation` are deterministic — never retried |
| Propagation | `fail_fast` aborts the run; otherwise the failure propagates as skips |
| Degradation | `continue_on_error` records the failure and continues with a null output |
| Cancellation | Cooperative and durable; works across workers, observed mid-node and during retry backoff |
| Persistence | State is written as it happens, so a crash leaves a truthful record |

A 4xx from an API is not retried (a client mistake will not fix itself);
429 and 5xx are. A malformed JSON reply from a model **is** retried, because
sampling is stochastic.

---

## Security

Full detail — including what this deliberately does *not* do — in
[docs/SECURITY.md](docs/SECURITY.md).

* **API key authentication**, enforced as middleware so a route added later
  is protected by default. Production refuses to start without keys unless
  `ALLOW_UNAUTHENTICATED=true` declares that a proxy handles it. Keys are
  compared in constant time and never logged, echoed or returned.
* **No `eval`/`exec`/`compile`/`__import__` anywhere in the engine.** A test
  greps the whole `backend/` tree to keep it that way.
* **AST sandbox** for all expressions: allowlisted node types only, attribute
  access rejected outright (killing the `().__class__.__bases__` escape
  family), calls only to pure helpers, hard caps on size, depth and CPU-shaped
  operations. 30 escape attempts are asserted to fail.
* **SSRF guard**: scheme allowlist, host allowlist, resolved-IP checks against
  private/loopback/link-local/metadata ranges, no redirect following, streamed
  response cap. Enforced again at run time after templates resolve.
* **Secrets** come from an allowlisted environment, with a hard denylist, and
  are redacted from every persisted field before it is written.
* **Closed node registry** — no shell node exists, and adding one is a
  reviewable code change.

> ⚠ `ALLOW_PRIVATE_NETWORK` defaults to `true` in `.env.example` so the
> quickstart can call a local API. **Set it to `false` for any shared
> deployment.** `docker-compose.yml` already defaults it to `false`.

---

## Example workflows

All four are in [`workflows/`](workflows/), validated and executed in CI.

1. **[Research Summarizer](workflows/research_summarizer.json)** —
   `Input → HTTP → Logic → LLM → Output`. Fetches sources from a live API,
   builds a corpus with sandboxed expressions, summarises to structured JSON.
2. **[Document Extraction](workflows/document_extraction.json)** —
   `Input → LLM → Transform → Validate → Condition → Output ×2`. Extracts
   invoice fields, normalises, validates against a schema, routes valid
   records and a review queue down separate branches.
3. **[Lead Enrichment](workflows/lead_enrichment.json)** —
   `Input → HTTP → Logic → LLM → Transform → Output`. Enriches a lead from a
   public profile API; `continue_on_error` degrades gracefully on a lookup
   miss instead of failing the run.
4. **[Support Ticket Classification](workflows/support_ticket_classification.json)** —
   `Input → LLM → Logic → Condition → {Escalation | Standard} → Output`.
   Classifies, scores urgency, branches, and joins back to one audit output.

```bash
python -m scripts.flowmesh validate workflows/lead_enrichment.json
python -m scripts.flowmesh run workflows/support_ticket_classification.json
```

---

## Evaluation

`workflows/tests/` holds eight reliability cases, each declaring what it
expects. A case designed to fail passes when it fails *in exactly the declared
way* — that is the point.

```bash
python -m evaluation.run_evaluation
```

Latest run — full report in
[`evaluation/results/latest.md`](evaluation/results/latest.md):

| Metric | Value |
| --- | --- |
| Cases run / passed | 12 / 12 (**100%**) |
| Workflows executed | 9 |
| Node success rate | 94.6% |
| Retry frequency | 0.081 extra attempts per executed node |
| Nodes completed / failed / skipped | 35 / 2 / 3 |
| Latency median / p95 | 64 ms / 1 964 ms |
| Failure categories observed | cancelled ×2, provider ×2, timeout ×2 |

The observed *workflow* success rate across the suite is 77.8%, because
several cases are meant to fail. The number that matters is the case pass
rate.

| Case | Expects | Observed |
| --- | --- | --- |
| Success | `COMPLETED` | ✅ |
| Invalid graph | rejected | ✅ `dangling_edge_target`, `duplicate_node_id` |
| Cycle | rejected | ✅ `cycle_detected` |
| Node failure | `FAILED` at that node | ✅ downstream never completes |
| Timeout | `FAILED` / `timeout` | ✅ |
| Retry then succeed | `COMPLETED`, 3 attempts | ✅ |
| Branch skip | untaken branch `SKIPPED` | ✅ |
| Blocked host | rejected | ✅ `url_not_allowed` |

Runs against the deterministic mock provider, so results are reproducible.
Token counts are local estimates (~4 chars/token) and are labelled as such
everywhere — never presented as billing data.

---

## Testing

```bash
pytest -q                # 242 tests
ruff check .             # lint
ruff format --check .    # formatting (a blocking gate in CI)
cd frontend && npx tsc --noEmit && npm run lint && npm run build

# the same suite against PostgreSQL
FLOWMESH_TEST_DATABASE_URL=postgresql+psycopg://user@localhost:5432/flowmesh pytest -q
```

| Suite | Tests | Covers |
| --- | --- | --- |
| `test_nodes.py` | 74 | Every node type: config validation, execution, error mapping, templating |
| `test_security.py` | 52 | Sandbox escapes, SSRF, secret redaction, output caps |
| `test_api.py` | 32 | CRUD, validation, execution, cancellation, history, metrics, shipped workflows |
| `test_engine.py` | 22 | Ordering, parallelism, branching, retries, timeouts, cancellation |
| `test_auth.py` | 21 | Key enforcement, the production startup gate, no key leakage |
| `test_graph_validation.py` | 21 | Structure, cycles, dependency ordering, reachability |
| `test_cancellation.py` | 13 | Durable cancel flag, cross-worker teardown, referential integrity |
| `test_migrations.py` | 7 | Upgrade, downgrade, and model/migration drift |

Timing-sensitive behaviour is asserted with timings, not just statuses —
`test_cancel_stops_a_running_execution` fails if a cancel takes longer than
1.5 s against a 5 s node, which is how the cancellation responsiveness bug
described below was caught.

---

## API

```
GET    /api/v1/health
GET    /api/v1/system/node-types | /system/providers | /system/config
GET    /api/v1/workflows                  POST   /api/v1/workflows
GET    /api/v1/workflows/{id}             PUT    /api/v1/workflows/{id}
DELETE /api/v1/workflows/{id}             POST   /api/v1/workflows/validate
POST   /api/v1/workflows/{id}/execute
GET    /api/v1/workflows/{id}/executions | /stats | /validate
GET    /api/v1/executions                 GET    /api/v1/executions/{id}
GET    /api/v1/executions/{id}/log        POST   /api/v1/executions/{id}/cancel
GET    /api/v1/metrics/dashboard
```

Interactive docs at `/docs`. Full reference: [docs/API.md](docs/API.md).

---

## Monitoring

The dashboard shows saved workflows, recent executions, success and failure
rates, average and p95 duration, node success rate, retry frequency, failure
categories, the nodes failing most often, and LLM/token usage.

Rates render as **“—” when there is no data**, never as 0% — a dashboard that
reports 0% success before anything has run is lying.

---

## Project structure

```
flowmesh/
├── backend/
│   ├── api/            routes: workflows, executions, system · API key auth
│   ├── engine/         graph · executor · context · templating · expressions
│   ├── nodes/          closed registry of seven typed handlers
│   ├── providers/      openai-compatible · ollama · deterministic mock
│   ├── models/         SQLAlchemy ORM
│   ├── schemas/        Pydantic request/response models
│   ├── services/       workflow · execution · metrics · secrets
│   ├── config.py       environment-driven settings
│   ├── db.py           async engine and sessions
│   └── main.py         FastAPI app
├── frontend/           Next.js editor (dependency-free canvas)
├── migrations/         Alembic revisions (schema is versioned, not implied)
├── workflows/          four examples + eight reliability fixtures
├── evaluation/         harness and measured results
├── tests/              242 tests
├── scripts/            seeding and the workflow CLI
├── docs/               architecture · API · security · nodes · deployment
├── .github/workflows/  CI
├── Dockerfile · docker-compose.yml · .env.example
```

---

## Limitations

Known and deliberate:

* **Authentication is a shared key, not identity.** Every valid key has full
  access — no users, no roles, no per-workflow permissions, and the log does
  not record who triggered a run. Multi-user deployments should terminate
  SSO at a proxy.
* **Runs execute in the API worker.** Cancellation is durable and works
  across workers, but scheduling is not: a run is owned by whichever process
  accepted it and does not survive that process restarting. A shared queue
  would fix both.
* **No loops or sub-workflows.** Cycles are rejected. Fan-out over a list and
  calling one workflow from another are not supported.
* **No streaming.** LLM responses are awaited whole; no token streaming to
  the UI.
* **No human-in-the-loop.** `WAITING` covers retry backoff, not "pause for
  approval".
* **Node handlers run in-process.** The sandbox covers expressions, not
  handler code itself.
* **No workflow versioning UI.** `version` increments and executions record
  which revision ran, but you cannot diff or roll back from the editor.
* **Mock provider is a simulator.** It produces deterministic, plausible
  output — useful for tests and demos, not a substitute for evaluating real
  model quality.

## Future improvements

Roughly in order of value:

1. Per-workflow permissions and OIDC/SSO on top of the existing key auth.
2. A durable queue (`SELECT … FOR UPDATE SKIP LOCKED`, or Redis) so runs
   survive a worker restart.
3. Loop / fan-out nodes with bounded iteration.
4. Sub-workflow nodes for composition.
5. Streaming node output over SSE to the canvas.
6. Human-approval nodes, using the existing `WAITING` state.
7. Scheduled and webhook triggers.
8. Per-run cost estimation from provider-reported token usage.
9. Workflow diffing and one-click rollback.
10. An LLM-judge evaluation suite for output quality, not just execution
    reliability.

## License

MIT
