# Filename: retention.py
# Created on: November 21, 2026
# Author: Lucas Araújo <araujolucas@dcc.ufmg.br>

"""Keep only the newest traces, deleting the rest in small batches (FR-13, FN-8)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from farejador.trace.store import TraceStore

logger = logging.getLogger(__name__)

# 100 runs with their children take about 10 to 16 ms; 500 took 67 ms or more (NFR-1.2).
BATCH_SIZE = 100
INTERVAL_SECONDS = 3600


def purge_excess(store: TraceStore, max_runs: int, *, batch_size: int = BATCH_SIZE) -> int:
    """Delete the oldest runs beyond ``max_runs`` and return how many were removed.

    Batches keep each write short, so the writer thread is never blocked for long.
    """
    deleted = 0
    while True:
        removed = store.delete_excess_runs(max_runs, batch_size)
        deleted += removed
        if removed < batch_size:
            return deleted


def run_maintenance(store: TraceStore, max_runs: int) -> tuple[int, int]:
    """One pass: mark abandoned runs as incomplete, then purge. Returns (stale, deleted)."""
    stale = store.mark_stale_running()
    deleted = purge_excess(store, max_runs)
    return stale, deleted


async def retention_loop(
    store: TraceStore,
    max_runs: int,
    *,
    interval_s: float = INTERVAL_SECONDS,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> None:
    """Run the maintenance at start and then every ``interval_s``; an error never ends the loop."""
    while True:
        try:
            stale, deleted = await asyncio.to_thread(run_maintenance, store, max_runs)
            logger.info(
                "trace maintenance finished",
                extra={"deleted_runs": deleted, "stale_runs": stale, "max_runs": max_runs},
            )
        except Exception as exc:  # an error must never end the loop
            logger.error("trace maintenance failed", extra={"error_type": type(exc).__name__})
        await sleep(interval_s)
