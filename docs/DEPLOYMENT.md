# Deployment

## Local (no services)

```bash
pip install -r requirements-dev.txt
cp .env.example .env                    # defaults to SQLite + the mock provider
uvicorn backend.main:app --reload --port 8000

cd frontend && npm install && npm run dev
```

SQLite and the deterministic mock provider mean this runs with no database
server, no API key and no network.

If port 8000 is taken, run the API elsewhere and point the UI at it:

```bash
uvicorn backend.main:app --port 8010
echo "NEXT_PUBLIC_API_URL=http://127.0.0.1:8010/api/v1" > frontend/.env.local
```

`NEXT_PUBLIC_API_URL` is baked into the browser bundle at build time, so it
must be the URL the *browser* will use — not an internal hostname.

## Running against Postgres on Windows

Use the project's own entrypoint:

```bash
python -m backend --port 8000          # add --reload for development
```

Since uvicorn 0.36 the server picks its event loop with an explicit
`loop_factory`, and on Windows that is `ProactorEventLoop`. psycopg's async
mode cannot run on Proactor, so plain `uvicorn backend.main:app` against
Postgres fails at startup. An explicit `loop_factory` overrides any global
policy, so this has to be fixed where the server is started -- which is what
`python -m backend` does, and only on the platform that needs it.

`uvicorn backend.main:app --reload` also works (reload mode already uses a
selector loop), as does SQLite with any launcher. On Linux and macOS, and in
the Docker images, none of this applies and plain `uvicorn` is fine.

If you launch `uvicorn` directly in the broken combination, startup fails
with an explicit message naming the fix rather than a driver-level error.

## Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

Brings up four services: `db` (Postgres 16), `api`, `seed` (one-shot, loads
the example workflows) and `web`. The API waits for Postgres to be genuinely
ready via a `pg_isready` healthcheck, not just started.

| Service | Port |
| --- | --- |
| web | 3000 |
| api | 8000 |
| db | 5432 |

Both images run as unprivileged users and are multi-stage, so no build
toolchain ships in the runtime layer.

## Schema management

`init_db()` runs `create_all` on startup, which is fine for development and
the containerised demo. For a real deployment, use Alembic (already a
dependency) and remove the `init_db()` call from the lifespan:

```bash
alembic init migrations
# point migrations/env.py at backend.models.Base.metadata
alembic revision --autogenerate -m "initial schema"
alembic upgrade head
```

## Production checklist

Configuration:

- [ ] `DATABASE_URL` → Postgres (`postgresql+psycopg://…`), not SQLite
- [ ] `ENVIRONMENT=production`, `DEBUG=false`
- [ ] `CORS_ORIGINS` → your real origins only
- [ ] `POSTGRES_PASSWORD` → a generated secret, not the default

Security — read [SECURITY.md](SECURITY.md) first:

- [ ] **`ALLOW_PRIVATE_NETWORK=false`** (the quickstart default is `true`)
- [ ] `HTTP_ALLOWLIST` → only the hosts your workflows genuinely call
- [ ] `SECRET_ALLOWLIST` → only the secrets workflows genuinely need
- [ ] Put an authenticating proxy in front — **FlowMesh ships no auth**
- [ ] Terminate TLS at the proxy

Operations:

- [ ] Run migrations instead of `create_all`
- [ ] Scrape `GET /api/v1/health` for liveness
- [ ] Back up Postgres; execution history is the audit trail
- [ ] Set `MAX_PARALLELISM` to what your provider quota tolerates

## Scaling notes

The live-run registry is **in-process**: `POST /executions/{id}/cancel`
cancels runs owned by the worker that receives the request. With several
workers behind a load balancer, a cancel may land on the wrong one — the run
is still marked cancelled in the database, but the in-flight node is not torn
down.

Fixing this properly means moving execution to a shared queue (Redis/Celery,
or `SELECT … FOR UPDATE SKIP LOCKED` on Postgres) with cancellation as a
row-level flag the worker polls. Until then, run a single API worker if
responsive cancellation matters, and scale vertically via `MAX_PARALLELISM`.

## Choosing a provider

| `LLM_PROVIDER` | Needs | Use for |
| --- | --- | --- |
| `mock` | nothing | CI, tests, demos, offline work |
| `openai` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` | OpenAI or any compatible gateway (vLLM, LM Studio, Together, OpenRouter, Groq, LiteLLM) |
| `ollama` | a running Ollama at `OLLAMA_BASE_URL` | local models, air-gapped deployments |

Per-node `provider` overrides the deployment default, so one workflow can mix
a local model for classification with a hosted one for generation.

From Docker, reach an Ollama on the host via
`OLLAMA_BASE_URL=http://host.docker.internal:11434` (already wired in
`docker-compose.yml`).
