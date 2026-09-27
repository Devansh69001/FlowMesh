"""CLI entry point: python -m evaluation.run_evaluation"""

import asyncio

from evaluation.harness import main

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
