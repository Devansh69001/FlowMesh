# Node reference

Seven node types. The registry in `backend/nodes/__init__.py` is the single
source of truth; `GET /api/v1/system/node-types` serves it to the editor, so
the palette can never drift from what the engine can run.

## References and expressions

Any string in a node config may embed references, resolved just before the
node runs:

| Syntax | Resolves to |
| --- | --- |
| `{{ input.customer.email }}` | the trigger payload |
| `{{ nodes.classify.output.label }}` | another node's output |
| `{{ nodes.classify.label }}` | shorthand for the same thing |
| `{{ input.items[0].id }}` | list indexing |
| `{{ secrets.OPENAI_API_KEY }}` | an allowlisted environment secret |
| `{{= score > 0.8 }}` | a sandboxed expression |

A string that is **exactly one** reference keeps the referenced value's type
(dict, list, number, bool). Anything else is string interpolation. A missing
key raises with the available keys listed, rather than silently producing
`null` and failing three nodes later.

Validation checks that a node only references nodes genuinely upstream of it,
so `reference_not_upstream` is caught at save time, not at 3am.

### Functions available in expressions

`len` `abs` `min` `max` `sum` `round` `int` `float` `str` `bool` `lower`
`upper` `strip` `startswith` `endswith` `contains` `get` `split` `join`
`slice` `matches` `pluck` `first` `last` `sorted` `keys` `values` `is_empty`
`default` `floor` `ceil`

There are no loops or comprehensions — `pluck(items, 'title')` covers the
common "give me this field from every object" case. See
[SECURITY.md](SECURITY.md) for why.

---

## input

Entry point. Exactly one per workflow, no incoming edges.

```json
{
  "fields": [
    {"name": "email", "type": "string", "required": true},
    {"name": "limit", "type": "integer", "required": false, "default": 10}
  ],
  "sample_input": {"email": "a@b.com"},
  "strict": false
}
```

Types: `string` `number` `integer` `boolean` `object` `array` `any`. A bad
payload fails at the edge of the system with a readable message. `strict`
rejects undeclared keys. `sample_input` is what the editor's **Run** button
sends.

**Output:** the validated payload.

---

## llm

Calls a model through the provider abstraction — never a vendor SDK.

```json
{
  "provider": "openai",
  "model": "gpt-4o-mini",
  "system_prompt": "You are a classifier. Reply with one JSON object.",
  "prompt": "Ticket: {{ input.body }}",
  "temperature": 0.0,
  "max_tokens": 400,
  "response_format": "json",
  "json_keys": ["category", "confidence"]
}
```

`response_format: "json"` parses the reply (tolerating markdown fences and
surrounding prose) and checks `json_keys` are present. A malformed reply
raises a **retryable** `provider` error — sampling is stochastic, so a second
attempt often succeeds.

**Output:** `{text, model, provider, finish_reason, latency_ms, usage}` plus,
in JSON mode, `json` and each of its keys flattened one level so downstream
nodes can write `{{ nodes.classify.category }}`.

Mock-only keys: `mock_response` (scripted reply) and `simulate`
(`{fail_times, error, delay_seconds, key}`) for fault injection. They are
ignored by real providers.

---

## http_request

Calls an allowlisted HTTP API.

```json
{
  "method": "GET",
  "url": "https://api.github.com/users/{{ input.handle }}",
  "headers": {"Authorization": "Bearer {{ secrets.DEMO_API_TOKEN }}"},
  "query": {"_limit": "{{ input.max }}"},
  "json_body": {"note": "{{ input.note }}"},
  "timeout_seconds": 15,
  "expected_status": [200, 201],
  "parse_json": true
}
```

Host allowlist, IP-level SSRF guard, no redirect following, streamed response
cap. `4xx` raises a non-retryable error (a client mistake will not fix
itself); `408`, `425`, `429` and `5xx` raise a retryable `network` error.

**Output:** `{status_code, ok, headers, elapsed_ms, url, bytes, json|text}`.
Cookie and auth headers are stripped from the recorded response.

---

## json_transform

Declarative reshaping plus optional validation. No code.

```json
{
  "mapping": {
    "email": "{{= lower(strip(nodes['x']['output']['email'])) }}",
    "amount": "{{= round(float(nodes['x']['output']['total']), 2) }}"
  },
  "pick": ["email", "amount"],
  "omit": ["internal_id"],
  "rename": {"old": "new"},
  "defaults": {"currency": "USD"},
  "schema": {
    "email":  {"type": "string", "required": true, "min_length": 5},
    "amount": {"type": "number", "required": true, "min": 0},
    "tier":   {"type": "string", "enum": ["free", "pro"]}
  },
  "on_invalid": "annotate"
}
```

Applied in order: mapping → pick → omit → rename → defaults → schema.
`on_invalid: "fail"` fails the node; `"annotate"` adds `_valid` and `_errors`
so a downstream condition can route the bad records — that is how the
Document Extraction example builds a review queue.

---

## condition

The branch point. Emits on the `true` or `false` handle; the untaken branch
is **skipped**, not failed.

```json
{
  "mode": "rules",
  "match": "all",
  "rules": [
    {"left": "{{ nodes.score.value }}", "operator": "gte", "right": 70},
    {"left": "{{ nodes.classify.category }}", "operator": "eq", "right": "billing"}
  ]
}
```

Operators: `eq` `ne` `gt` `gte` `lt` `lte` `contains` `not_contains`
`starts_with` `ends_with` `in` `not_in` `is_empty` `is_not_empty` `matches`.
String `eq` is case- and whitespace-insensitive.

Or `mode: "expression"` with a sandboxed expression.

**Output:** `{result, branch, evaluated}` — `evaluated` records each rule's
inputs and outcome, so a surprising branch is debuggable from the log.

---

## logic

Computed fields, via the AST sandbox.

```json
{
  "expressions": {
    "subtotal": "input['price'] * input['qty']",
    "tax":      "round(subtotal * 0.2, 2)",
    "total":    "subtotal + tax"
  }
}
```

Evaluated in order; later expressions can use earlier names. Expressions are
read from the **raw** config, never from interpolated strings — code-like
values must not be assembled by string substitution.

**Output:** `{name: value}` for each expression.

---

## output

Terminal node; shapes the run's result. No outgoing edges.

```json
{
  "label": "accepted",
  "mapping": {"status": "ok", "id": "{{ input.id }}"}
}
```

A workflow may have several output nodes (one per branch). Whichever actually
execute contribute to the result; if more than one runs, results are keyed by
node id. With no `mapping` or `value`, the upstream output passes through.

---

## Per-node reliability settings

Available on every node type:

```json
{
  "timeout_seconds": 30,
  "continue_on_error": false,
  "retry": {
    "max_attempts": 3,
    "backoff_seconds": 0.5,
    "backoff_multiplier": 2.0,
    "max_backoff_seconds": 30.0,
    "retry_on": ["network", "timeout", "provider", "internal"]
  }
}
```

`retry_on` cannot include `security` or `validation` — those failures are
deterministic, so retrying only burns time. `continue_on_error` records the
failure but lets downstream nodes run with a `null` output, which is how the
Lead Enrichment example degrades when a profile lookup misses instead of
failing the whole run.
