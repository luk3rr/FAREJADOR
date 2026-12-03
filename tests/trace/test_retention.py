# Filename: test_retention.py
# Created on: November 21, 2026
# Author: Lucas Araújo <araujolucas@dcc.ufmg.br>

import asyncio
import logging
from pathlib import Path

import pytest
from tests.trace.helpers import Clock, begin, finding, finish, make_store, one_step

from farejador.trace.retention import purge_excess, retention_loop, run_maintenance
from farejador.trace.store import TraceStore, open_readonly


def _count(tmp_path: Path, table: str) -> int:
    conn = open_readonly(tmp_path / "trace.db")
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608


def test_only_the_newest_runs_are_kept_whatever_their_age(tmp_path: Path) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    runs = []
    for number in range(4):
        runs.append(begin(store, key=f"k{number}"))
        finish(store, runs[-1])
        clock.advance(days=400)

    assert purge_excess(store, max_runs=2) == 2
    conn = open_readonly(tmp_path / "trace.db")
    assert [r[0] for r in conn.execute("SELECT id FROM trace_run ORDER BY id")] == runs[2:]


def test_nothing_is_deleted_up_to_the_limit(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    for number in range(3):
        finish(store, begin(store, key=f"k{number}"))
    assert purge_excess(store, max_runs=3) == 0
    assert store.count_runs() == 3


def test_the_children_are_deleted_together_with_the_run(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    run_id = begin(store)
    one_step(store, run_id)
    store.add_finding(run_id, finding())
    finish(store, run_id)
    purge_excess(store, max_runs=0)
    for table in ("trace_run", "trace_step", "trace_tool_result", "trace_finding"):
        assert _count(tmp_path, table) == 0, table


def test_a_running_run_is_never_deleted(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    running = begin(store, key="running")
    finish(store, begin(store, key="done"))
    newest = begin(store, key="newest")
    finish(store, newest)

    assert purge_excess(store, max_runs=1) == 1
    conn = open_readonly(tmp_path / "trace.db")
    assert [r[0] for r in conn.execute("SELECT id FROM trace_run ORDER BY id")] == [running, newest]


def test_many_runs_are_deleted_in_batches(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    for number in range(25):
        finish(store, begin(store, key=f"k{number}", pr=number + 1))
    assert purge_excess(store, max_runs=3, batch_size=10) == 22
    assert store.count_runs() == 3


def test_maintenance_marks_stale_runs_and_purges(tmp_path: Path) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    begin(store, key="gone")
    begin(store, key="stuck")
    clock.advance(hours=2)
    # both were abandoned, so both are marked and the older one can be purged
    assert run_maintenance(store, max_runs=1) == (2, 1)


async def test_the_loop_runs_at_start_then_every_interval_and_logs_the_count(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock = Clock()
    store = make_store(tmp_path, clock)
    for key in ("old", "new"):
        finish(store, begin(store, key=key))
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    with caplog.at_level(logging.INFO), pytest.raises(asyncio.CancelledError):
        await retention_loop(store, 1, interval_s=86400, sleep=fake_sleep)
    assert waits == [86400, 86400]
    messages = [r for r in caplog.records if r.getMessage() == "trace maintenance finished"]
    assert len(messages) == 2
    assert messages[0].deleted_runs == 1  # type: ignore[attr-defined]
    assert messages[1].deleted_runs == 0  # type: ignore[attr-defined]


async def test_an_error_in_the_maintenance_is_logged_and_never_ends_the_loop(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = TraceStore(tmp_path / "trace.db")  # never opened: every pass fails
    calls = 0

    async def fake_sleep(_seconds: float) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise asyncio.CancelledError

    with caplog.at_level(logging.ERROR), pytest.raises(asyncio.CancelledError):
        await retention_loop(store, 100, sleep=fake_sleep)
    assert calls == 3
    assert len([r for r in caplog.records if "maintenance failed" in r.getMessage()]) == 3
