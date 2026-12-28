# Security model

A workflow document is **user input that the server executes**. Everything
below follows from taking that seriously.

## Threat model

| Adversary | Capability assumed | What they must not achieve |
| --- | --- | --- |
| Workflow author | Full control of the workflow JSON | Code execution on the host, filesystem access, reading arbitrary env vars, reaching internal network services |
| Upstream API / model | Controls response bodies | Injecting values that become code, or blowing up memory |
| Anyone reading the UI | Sees the execution log | Recovering secret values |

FlowMesh has **no authentication layer**. It is designed to sit behind one —
see [Limitations](#what-this-does-not-do).

## 0. Authentication

Every endpoint except the public set requires an API key once `API_KEYS` is
configured.

* Keys are presented as `X-API-Key: <key>` or `Authorization: Bearer <key>`.
* Comparison uses `hmac.compare_digest` against every configured key, so
  rejection takes the same time regardless of how much of a key was right,
  and timing does not reveal how many keys exist.
* It is **middleware, not a per-route dependency** -- a route added later is
  protected by default rather than silently public.
* `ENVIRONMENT=production` with no keys **refuses to start**, unless
  `ALLOW_UNAUTHENTICATED=true` says an upstream proxy handles it. That is an
  explicit decision recorded in the environment, not an unset variable.
* Keys are never logged, never echoed in an error, and never returned by any
  endpoint. `GET /system/config` reports only how many are configured.
* `PUBLIC_PATHS` keeps `/health`, `/` and the docs reachable, so load
  balancer probes still work.

Generate a key with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

`tests/test_auth.py` asserts both halves: configured keys are enforced on
every endpoint, and no key value leaves the process.

## 1. No arbitrary code execution

There is no `eval`, `exec`, `compile` or `__import__` anywhere in the engine.
A test enforces this by grepping the whole `backend/` tree for bare calls, so
a future refactor cannot quietly reintroduce one:

```
tests/test_security.py::TestExpressionSandbox::test_no_eval_or_exec_in_the_engine_source
```

Expressions (`{{= ... }}`, condition expressions, logic nodes) go through
`backend/engine/expressions.py`, which:

* parses with `ast.parse(..., mode="eval")` and walks the tree itself;
* allows only the node types in `_ALLOWED_NODES`;
* **rejects attribute access outright** — this removes the entire
  `().__class__.__bases__[0].__subclasses__()` escape family in one rule;
* allows calls only to a fixed table of pure helpers (`len`, `lower`, `get`,
  `pluck`, …), and only when the callee is a bare allowlisted `Name`;
* refuses comprehensions, lambdas, generators, imports, assignment, f-strings
  and the walrus operator;
* caps source length (2 000 chars), AST node count (300), nesting depth (25),
  string results (20 000 chars), container size (1 000) and exponent (64);
* refuses sequence repetition (`"a" * 10**9`) as a memory bomb.

`tests/test_security.py` runs 30 escape attempts — `__import__`, `open`,
`globals`, `getattr`, subclass walking, comprehensions, lambdas, memory
bombs — and asserts every one is refused.

## 2. SSRF defence on the HTTP node

Outbound HTTP is the most dangerous capability here, so it is fenced in
`backend/nodes/http_node.py`:

* **Scheme allowlist** — `http` and `https` only. `file://`, `ftp://`,
  `gopher://` and `data:` are refused.
* **Host allowlist** — the hostname must appear in `HTTP_ALLOWLIST`, or match
  a leading-dot domain entry (`.internal.example.com`). Anything else is
  refused *before a socket is opened*.
* **IP-level guard** — the hostname is resolved and **every** returned
  address is checked. Private, loopback, link-local, multicast, reserved and
  unspecified ranges are refused unless `ALLOW_PRIVATE_NETWORK=true`. This is
  what stops `169.254.169.254` (cloud instance metadata).
* **No redirect following** — a `302` to a metadata endpoint is the classic
  escape, so redirects are surfaced as data rather than followed.
* **Response cap** — the body is streamed and aborted past
  `HTTP_MAX_RESPONSE_BYTES`.
* **Credentials in the URL** (`https://user:pass@host/`) are refused.

The allowlist is checked twice: statically at save time for literal URLs, and
again at run time after templates are resolved — because
`https://{{ input.host }}/x` cannot be checked statically, and that is
exactly the path an attacker would use.

> `ALLOW_PRIVATE_NETWORK` defaults to `true` in `.env.example` so the
> quickstart can call a local dev API. **Set it to `false` for any shared or
> production deployment.** `docker-compose.yml` already defaults it to
> `false`.

## 3. Secrets

Referencing `{{ secrets.NAME }}` without a gate would be an
arbitrary-environment-read primitive: a workflow could echo `DATABASE_URL`
into an HTTP body. So:

* only names in `SECRET_ALLOWLIST` are readable at all;
* a `HARD_DENYLIST` (`DATABASE_URL`, `AWS_SECRET_ACCESS_KEY`, `PATH`,
  `USERPROFILE`, …) is refused even if someone adds it to the allowlist;
* every resolved value is registered with the run and **scrubbed from every
  persisted field** — node output summaries, error messages, logs and the
  final output — before anything is written;
* the API exposes secret *names* and whether they are set, never values.

`test_secret_values_are_redacted_from_the_execution_log` asserts a secret used
in a node config never appears in any persisted field.

## 4. Resource limits

| Limit | Setting | Default |
| --- | --- | --- |
| Nodes per workflow | `MAX_NODES_PER_WORKFLOW` | 200 |
| Node timeout | `MAX_NODE_TIMEOUT_SECONDS` | 300 s |
| Workflow timeout | `MAX_WORKFLOW_TIMEOUT_SECONDS` | 1800 s |
| Retry attempts | `MAX_RETRY_ATTEMPTS` | 5 |
| Concurrent nodes | `MAX_PARALLELISM` | 8 |
| Node output size | `MAX_OUTPUT_BYTES` | 256 KB |
| HTTP response size | `HTTP_MAX_RESPONSE_BYTES` | 1 MB |

Cycles are rejected at validation time, so the engine cannot be made to loop
forever. The outer workflow timeout bounds any run the per-node timeouts miss.

## 5. What is not permitted, by construction

* Arbitrary shell execution — there is no node type that runs a command, and
  the registry is a closed table in `backend/nodes/__init__.py`. Adding one
  is a reviewable code change, not something a workflow document can do.
* Filesystem access from a node — no node handler imports `open`, `pathlib`
  or `os`.
* Unrestricted `eval` / `exec` — see §1.
* Reading environment variables other than allowlisted secrets — see §3.

## What this does not do

Stated plainly, because a security section that only lists wins is not useful:

* **Authentication is a shared key, not identity.** Every valid key has full
  access: there are no users, roles or per-workflow permissions, and the
  execution log does not record who triggered a run. For multi-user
  deployments, terminate OIDC/SSO at a proxy and set
  `ALLOW_UNAUTHENTICATED=true`.
* **No per-tenant isolation.** One shared allowlist, one shared secret list.
* **No outbound rate limiting.** A workflow can call an allowlisted host in a
  tight sequence; limit at the gateway if that matters.
* **Node handlers run in-process.** The sandbox covers *expressions*, not the
  handlers themselves. A bug in a handler is a bug in the server. Full
  isolation would need a separate worker process or container per node.
* **No signing or provenance** on workflow documents.

## Reporting

Found something? Open a private security advisory on the repository rather
than a public issue.
