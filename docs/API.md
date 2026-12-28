# API reference

Base path: `/api/v1`. Interactive docs: `http://localhost:8000/docs`
(OpenAPI at `/openapi.json`).

## Authentication

When the server has `API_KEYS` configured, every endpoint except `/`,
`/docs`, `/openapi.json` and `/health` requires a key:

```bash
curl -H "X-API-Key: $FLOWMESH_KEY" http://localhost:8000/api/v1/workflows
curl -H "Authorization: Bearer $FLOWMESH_KEY" http://localhost:8000/api/v1/workflows
```

A missing or wrong key returns `401` with `WWW-Authenticate: Bearer`:

```json
{"error": "unauthorized",
 "message": "A valid API key is required. Send it as an 'X-API-Key' header or 'Authorization: Bearer <key>'."}
```

With no keys configured the API is open — the default for local development,
and refused at startup in production unless `ALLOW_UNAUTHENTICATED=true`.

## Conventions

* All bodies are JSON.
* Errors return `{"detail": ...}`. Validation failures carry the full issue
  list so a client can highlight the offending node.
* Rates are `null`, never `0`, when there is nothing to compute them from.

| Status | Meaning |
| --- | --- |
| 200 / 201 / 204 | success |
| 404 | workflow or execution not found |
| 422 | graph is invalid (body carries `issues`) |
| 401 | missing or invalid API key |
| 403 | blocked by a security policy |

---

## System

### `GET /health`
Liveness plus a real database round-trip. Used by the compose healthcheck.

```json
{"status":"ok","version":"1.0.0","environment":"development",
 "database":{"ok":true,"dialect":"sqlite+aiosqlite","error":null}}
```

### `GET /system/node-types`
The node catalogue the editor builds its palette from.

### `GET /system/providers`
Configured providers and reachability. Never returns key material —
`api_key_configured` is a boolean.

### `GET /system/config`
Non-sensitive limits and security config: the HTTP allowlist, whether private
networking is permitted, and secret **names** with a `configured` flag.

---

## Workflows

### `GET /workflows`
Query: `limit` (1–200, default 50), `offset`, `search`.

```json
{"items": [{"id":"…","name":"…","version":1,"node_count":7,"edge_count":7,
            "created_at":"…","updated_at":"…"}],
 "total": 4, "limit": 50, "offset": 0}
```

### `POST /workflows` → 201
```json
{"name": "My workflow", "description": "", "graph": {"nodes": [], "edges": [], "settings": {}}}
```
The graph is validated first; an invalid graph is never persisted.

```json
// 422
{"detail": {"message": "workflow graph is invalid",
            "issues": [{"severity":"error","code":"dangling_edge_target",
                        "message":"edge 'e1' references unknown target node 'ghost'",
                        "node_id":null,"edge_id":"e1","path":null}]}}
```

### `GET /workflows/{id}` · `PUT /workflows/{id}` · `DELETE /workflows/{id}`

`PUT` takes any subset of `{name, description, graph}`. **`version`
increments only when the graph actually changes** — renaming does not
invalidate the record of which revision ran. `DELETE` returns 204 and
cascades to the workflow's executions.

### `POST /workflows/validate`
Validate a graph without saving it. This is what the editor calls as you
type.

```json
{"valid": true, "issues": [],
 "execution_layers": [["ticket"],["classify"],["route"],["escalation","standard"],["routed"]],
 "node_count": 7, "edge_count": 7}
```

Issue codes include `empty_graph`, `duplicate_node_id`, `dangling_edge_source`,
`dangling_edge_target`, `self_loop`, `cycle_detected`, `missing_input_node`,
`multiple_input_nodes`, `input_has_incoming_edge`, `output_has_outgoing_edge`,
`invalid_condition_handle`, `invalid_source_handle`, `unknown_reference`,
`reference_not_upstream`, `unsupported_node_type`, plus per-node config codes.
Warnings (non-blocking): `orphan_node`, `unreachable_node`,
`condition_branch_unconnected`, `missing_output_node`, `inline_credential`,
`provider_unconfigured`.

### `GET /workflows/{id}/validate`
Validate the saved graph.

### `POST /workflows/{id}/execute`
```json
{"input": {"ticket_id": "T-1", "body": "…"}, "wait": true}
```

`wait: true` runs inline and returns the finished execution. `wait: false`
returns a `QUEUED` execution immediately; poll `GET /executions/{id}`.

Returns an `ExecutionRead`: status, output, error, `error_category`,
`failed_node_id`, `metrics`, timings, and `node_executions` — the log.

### `GET /workflows/{id}/executions` · `GET /workflows/{id}/stats`

Per-workflow history and rollup (`executions`, `completed`, `failed`,
`success_rate`, `avg_duration_ms`, `last_status`).

---

## Executions

### `GET /executions`
Query: `workflow_id`, `status`, `limit`, `offset`, `since_days`.

### `GET /executions/{id}`
Full execution including the per-node log.

### `GET /executions/{id}/log`
Just the log rows:

```json
[{"node_id":"classify","node_type":"llm","name":"Classify","status":"COMPLETED",
  "attempts":1,"max_attempts":3,
  "started_at":"2026-09-24T07:05:44.123456+00:00",
  "finished_at":"2026-09-24T07:05:44.131456+00:00",
  "duration_ms":8,
  "output_summary":{"category":"billing","confidence":0.91},
  "error":null,"error_category":null,
  "token_usage":{"prompt_tokens":109,"completion_tokens":43,
                 "total_tokens":152,"reported":false},
  "branch":null,"logs":["… calling provider=mock model=mock-small format=json"]}]
```

Output summaries are truncated and secret-redacted **before** they are
persisted, so nothing sensitive can be read back through this endpoint.
`token_usage.reported: false` means the figure was estimated locally, not
reported by the vendor.

### `POST /executions/{id}/cancel`
Cooperative cancellation. The engine observes the flag at every wait point —
including mid-node and during retry backoff — so an in-flight node is torn
down rather than waited out. A run that has not started is marked `CANCELLED`
directly.

---

## Metrics

### `GET /metrics/dashboard?window_days=30`

Everything the dashboard needs in one request: counts by status, workflow and
node success rates, average and p95 duration, retry rate, failure categories,
top node failures, runs per day, recent executions and token usage.

Success rate is measured over **finished** runs only — counting in-flight runs
as failures would make the number drift with load.

---

## Execution states

| Status | Meaning |
| --- | --- |
| `QUEUED` | created, not started |
| `RUNNING` | at least one node executing |
| `WAITING` | blocked on retry backoff |
| `COMPLETED` | every reachable node resolved successfully |
| `FAILED` | a node failed unrecoverably, or a timeout elapsed |
| `CANCELLED` | stopped on request |

Node statuses add `SKIPPED` (branch not taken — not a failure).

## Error categories

`validation` `timeout` `network` `provider` `security` `configuration`
`transform` `cancelled` `internal`

These drive both retry policy and the dashboard's failure breakdown, so
aggregation never depends on string-matching an error message.
