"""Run the FlowMesh API: ``python -m backend``.

This exists because of one platform detail. Since uvicorn 0.36 the server
picks its event loop with an explicit ``loop_factory``, and on Windows that
is ``ProactorEventLoop``. psycopg's async mode refuses to run on Proactor, so
``uvicorn backend.main:app`` against Postgres dies at startup with

    InterfaceError: Psycopg cannot use the 'ProactorEventLoop'

An explicit ``loop_factory`` beats any global policy, so setting the policy
from library code cannot fix it -- the server has to be started on a loop the
driver supports. That is what this entrypoint does, and only when it is
actually needed (Windows + an async Postgres driver). Everywhere else it
defers to uvicorn's own defaults.

    python -m backend
    python -m backend --reload --port 8001
"""

from __future__ import annotations

import argparse
import asyncio
import selectors
import sys
from collections.abc import Callable

import uvicorn

from backend.config import settings


def needs_selector_loop() -> bool:
    """True when the configured driver cannot run on this platform's default."""
    if sys.platform != "win32":
        return False
    return "psycopg" in settings.database_url


def selector_loop_factory() -> Callable[[], asyncio.AbstractEventLoop]:
    return lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    config = uvicorn.Config(
        "backend.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level,
    )

    if not needs_selector_loop():
        uvicorn.Server(config).run()
        return 0

    server = uvicorn.Server(config)
    if args.reload:
        # Reload runs the app in a subprocess, and uvicorn already uses a
        # selector loop in that mode, so its own runner is correct here.
        server.run()
        return 0

    print(
        "[flowmesh] Windows + async Postgres: starting on a selector event loop",
        file=sys.stderr,
    )
    if sys.version_info >= (3, 12):
        asyncio.run(server.serve(), loop_factory=selector_loop_factory())
    else:  # pragma: no cover - 3.11 has no loop_factory argument
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(server.serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
