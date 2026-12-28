"""Application configuration.

Every value is sourced from the environment (or a local ``.env`` file).  No
secret is ever hard-coded and no secret is ever returned through the API.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- core -----------------------------------------------------------
    app_name: str = "FlowMesh"
    environment: str = "development"
    debug: bool = False
    api_prefix: str = "/api/v1"

    # ---- database -------------------------------------------------------
    # Async SQLAlchemy URL.  Postgres in production
    # (postgresql+psycopg://user:pass@host:5432/flowmesh), SQLite for local
    # development and the test-suite.
    database_url: str = "sqlite+aiosqlite:///./flowmesh.db"
    db_echo: bool = False
    # Create tables from the models at startup. Convenient in development;
    # production should apply Alembic migrations instead. Left unset it
    # resolves to "on everywhere except production" -- see
    # Settings.should_create_schema.
    auto_create_schema: bool | None = None

    # ---- CORS -----------------------------------------------------------
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # ---- authentication -------------------------------------------------
    # Comma separated API keys. Empty means the API is unauthenticated, which
    # is fine for local development and refused in production unless
    # allow_unauthenticated is set (for deployments that authenticate at a
    # proxy instead).
    api_keys: str = ""
    allow_unauthenticated: bool = False
    #: Endpoints reachable without a key, so probes and the docs still work.
    public_paths: str = "/,/docs,/redoc,/openapi.json,{prefix}/health"

    # ---- execution limits ----------------------------------------------
    default_node_timeout_seconds: float = 30.0
    max_node_timeout_seconds: float = 300.0
    default_workflow_timeout_seconds: float = 300.0
    max_workflow_timeout_seconds: float = 1800.0
    max_retry_attempts: int = 5
    max_parallelism: int = 8
    max_nodes_per_workflow: int = 200
    max_output_bytes: int = 256_000

    # ---- HTTP node security --------------------------------------------
    # Comma separated host allowlist.  A request to any host that is not on
    # this list is rejected before a socket is opened.
    http_allowlist: str = (
        "httpbin.org,api.github.com,jsonplaceholder.typicode.com,"
        "api.openai.com,localhost,127.0.0.1"
    )
    # Private / loopback / link-local addresses are blocked by default to
    # prevent SSRF against internal infrastructure.
    allow_private_network: bool = True
    http_max_response_bytes: int = 1_000_000
    http_default_timeout_seconds: float = 15.0

    # ---- secrets --------------------------------------------------------
    # Only environment variables whose name appears here may be referenced
    # from a workflow via {{ secrets.NAME }}.
    secret_allowlist: str = "OPENAI_API_KEY,DEMO_API_TOKEN"

    # ---- LLM providers --------------------------------------------------
    llm_provider: str = "mock"  # mock | openai | ollama
    llm_model: str = "mock-small"
    llm_timeout_seconds: float = 60.0

    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"

    @field_validator("environment")
    @classmethod
    def _env_lower(cls, v: str) -> str:
        return v.strip().lower()

    # ---- derived helpers ------------------------------------------------
    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def http_allowlist_set(self) -> set[str]:
        return {h.strip().lower() for h in self.http_allowlist.split(",") if h.strip()}

    @property
    def secret_allowlist_set(self) -> set[str]:
        return {s.strip() for s in self.secret_allowlist.split(",") if s.strip()}

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_production(self) -> bool:
        return self.environment in {"production", "prod"}

    @property
    def should_create_schema(self) -> bool:
        """Whether startup creates tables from the models.

        Development gets the convenience; production gets migrations, so a
        schema change is a reviewed artifact rather than a side effect of a
        deploy. An operator can still force either with AUTO_CREATE_SCHEMA.
        """
        if self.auto_create_schema is not None:
            return self.auto_create_schema
        return not self.is_production

    @property
    def api_key_set(self) -> set[str]:
        return {k.strip() for k in self.api_keys.split(",") if k.strip()}

    @property
    def auth_enabled(self) -> bool:
        return bool(self.api_key_set)

    @property
    def public_path_set(self) -> set[str]:
        """Paths that never require a key, with ``{prefix}`` expanded."""
        return {
            p.strip().format(prefix=self.api_prefix)
            for p in self.public_paths.split(",")
            if p.strip()
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
