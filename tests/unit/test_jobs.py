"""Job queue: results, failures, cancel, idempotency, restart safety (NFR-R1, MCP-6, BAT-4,
AC-10)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from fvs.atomic import TMP_SUFFIX
from fvs.core import Core
from fvs.errors import ErrorCode, FvsError
from fvs.jobs import JobCancelled, JobContext, JobQueue
from fvs.timeutil import now_iso
from tests.conftest import capture_events, wait_for


def _state(core: Core, job_id: str) -> str:
    return core.jobs.get(job_id)["state"]


def _add_project(core: Core, pid: str = "p1") -> None:
    with core.db.connect() as conn:
        conn.execute("INSERT INTO projects (id, number, title, slug, created_at, updated_at) "
                     "VALUES (?, 1, 'T', 't', ?, ?)", (pid, now_iso(), now_iso()))


def _project_flag(core: Core, pid: str = "p1") -> tuple[int, str | None]:
    with core.db.connect() as conn:
        row = conn.execute("SELECT failed, last_error FROM projects WHERE id = ?",
                           (pid,)).fetchone()
    return row["failed"], row["last_error"]


@pytest.fixture
def running(core: Core) -> Core:
    def echo(ctx: JobContext) -> dict:
        ctx.progress(0.5, "halfway")
        return {"summary": f"Echoed {ctx.payload.get('x')}.", "x": ctx.payload.get("x")}

    def fail(ctx: JobContext) -> dict:
        raise FvsError(ErrorCode.CLIP_UNREADABLE, "The clip could not be read.",
                       "Re-export it as MP4 and try again.")

    def crash(ctx: JobContext) -> dict:
        raise ValueError("unexpected")

    def slow(ctx: JobContext) -> dict:
        while not ctx.cancelled:
            time.sleep(0.02)
        raise JobCancelled()

    for kind, fn in {"echo": echo, "fail": fail, "crash": crash, "slow": slow}.items():
        core.jobs.register(kind, fn)
    core.jobs.start()
    return core


def test_job_runs_to_done_with_result_progress_and_activity(
        running: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    events = capture_events(running, monkeypatch)
    job = running.jobs.submit("echo", {"x": 7})
    wait_for(lambda: _state(running, job["id"]) == "done")
    done = running.jobs.get(job["id"])
    assert done["result"] == {"summary": "Echoed 7.", "x": 7}
    assert done["progress"] == 1.0
    assert any(e["type"] == "job_progress" and e["note"] == "halfway" for e in events)
    # The activity line is written just after the job is marked done.
    wait_for(lambda: any(a["summary"] == "Echoed 7." for a in running.activity.recent(5)))


def test_failure_sets_and_success_clears_the_project_flag(running: Core) -> None:
    _add_project(running)
    job = running.jobs.submit("fail", project_id="p1")
    wait_for(lambda: _state(running, job["id"]) == "failed")
    err = running.jobs.get(job["id"])["error"]
    assert err["code"] == "CLIP_UNREADABLE" and "Re-export" in err["fix"]
    failed, last_error = _project_flag(running)
    assert failed == 1 and json.loads(last_error)["code"] == "CLIP_UNREADABLE"

    job2 = running.jobs.submit("echo", project_id="p1")
    wait_for(lambda: _state(running, job2["id"]) == "done")
    assert _project_flag(running) == (0, None)


def test_unexpected_error_fails_cleanly_and_worker_survives(running: Core) -> None:
    job = running.jobs.submit("crash")
    wait_for(lambda: _state(running, job["id"]) == "failed")
    assert running.jobs.get(job["id"])["error"]["code"] == "INTERNAL"
    job2 = running.jobs.submit("echo")
    wait_for(lambda: _state(running, job2["id"]) == "done")


def test_same_inputs_do_not_start_a_duplicate(running: Core) -> None:
    a = running.jobs.submit("echo", {"x": 1}, idempotency_key="render:abc")
    b = running.jobs.submit("echo", {"x": 1}, idempotency_key="render:abc")
    assert a["id"] == b["id"]
    wait_for(lambda: _state(running, a["id"]) == "done")
    assert running.jobs.submit("echo", idempotency_key="render:abc")["id"] == a["id"]


def test_a_failed_job_can_be_retried_with_the_same_key(running: Core) -> None:
    a = running.jobs.submit("fail", idempotency_key="k")
    wait_for(lambda: _state(running, a["id"]) == "failed")
    assert running.jobs.submit("fail", idempotency_key="k")["id"] != a["id"]


def test_cancel_running_job(running: Core) -> None:
    job = running.jobs.submit("slow")
    wait_for(lambda: _state(running, job["id"]) == "running")
    running.jobs.cancel(job["id"])
    wait_for(lambda: _state(running, job["id"]) == "cancelled")


def test_cancel_queued_job(core: Core) -> None:  # no workers started
    job = core.jobs.submit("echo")
    assert core.jobs.cancel(job["id"])["state"] == "cancelled"


def test_unknown_job_is_not_found(core: Core) -> None:
    with pytest.raises(FvsError) as info:
        core.jobs.get("nope")
    assert info.value.code == ErrorCode.NOT_FOUND


def _insert_running(core: Core, job_id: str, attempt: int) -> None:
    at = now_iso()
    with core.db.connect() as conn:
        conn.execute("INSERT INTO jobs (id, kind, state, attempt, created_at, started_at, "
                     "updated_at) VALUES (?, 'render', 'running', ?, ?, ?, ?)",
                     (job_id, attempt, at, at, at))


def test_restart_requeues_once_then_fails_and_removes_temp_files(core: Core) -> None:
    _insert_running(core, "j1", attempt=1)
    _insert_running(core, "j2", attempt=2)
    tmp = core.config.folders.expanded().workspace / "projects" / f"r.mp4{TMP_SUFFIX}"
    tmp.write_bytes(b"half a render")

    counts = core.jobs.recover()

    assert counts == {"requeued": 1, "failed": 1, "cancelled": 0, "temp_files_removed": 1}
    j1, j2 = core.jobs.get("j1"), core.jobs.get("j2")
    assert (j1["state"], j1["attempt"]) == ("queued", 2)
    assert j2["state"] == "failed" and j2["error"]["code"] == "JOB_INTERRUPTED"
    assert not tmp.exists()


def test_stopping_mid_job_leaves_it_for_recovery(home: Path) -> None:
    core = Core.open(home)
    started = threading.Event()

    def slow(ctx: JobContext) -> dict:
        started.set()
        while not ctx.cancelled:
            time.sleep(0.02)
        raise JobCancelled()

    core.jobs.register("slow", slow)
    core.jobs.start()
    job = core.jobs.submit("slow")
    assert started.wait(5)
    core.jobs.stop(timeout=5)
    assert _state(core, job["id"]) == "running"  # as if the app was killed

    again = JobQueue(core.db, core.bus, core.activity, workers=1,
                     workspace=core.config.folders.expanded().workspace)
    again.recover()
    assert (again.get(job["id"])["state"], again.get(job["id"])["attempt"]) == ("queued", 2)


def test_idle_workers_sleep_instead_of_polling(running: Core,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """An idle core must not open a database write every second per worker."""
    claims: list[float] = []
    real = running.jobs._claim

    def counting(only: frozenset[str] | None = None) -> dict | None:
        claims.append(time.monotonic())
        return real(only)

    monkeypatch.setattr(running.jobs, "_claim", counting)
    time.sleep(2.5)  # long enough for the old 1 s polling to show up several times
    assert len(claims) <= running.jobs.n_workers + 1  # at most one late wake-up each
    job = running.jobs.submit("echo", {"x": 1})  # and a new job still starts at once
    wait_for(lambda: _state(running, job["id"]) == "done", timeout=5)


def test_rest_is_a_share_of_the_work_with_a_ceiling(core: Core) -> None:
    core.jobs.rest_percent = lambda: 25
    assert core.jobs.rest_s(8.0) == 2.0
    assert core.jobs.rest_s(1000.0) == 30.0
    core.jobs.rest_percent = lambda: 0
    assert core.jobs.rest_s(8.0) == 0.0


def test_a_cancel_ends_the_rest_at_once(core: Core) -> None:
    core.jobs.rest_percent = lambda: 100
    ev = threading.Event()
    ctx = JobContext(core.jobs, {"id": "j", "kind": "k", "project_id": None,
                                 "payload": "{}"}, ev)
    threading.Timer(0.1, ev.set).start()
    began = time.monotonic()
    with pytest.raises(JobCancelled):
        ctx.rest(20.0)
    assert time.monotonic() - began < 2.0


def test_a_voiceover_does_not_wait_behind_heavy_work(home: Path) -> None:
    core = Core.open(home)
    release, order = threading.Event(), []

    def heavy(ctx: JobContext) -> dict:
        release.wait(5)
        order.append("render")
        return {}

    def voice(ctx: JobContext) -> dict:
        order.append("voice")
        return {}

    jobs = JobQueue(core.db, core.bus, core.activity, workers=1,
                    workspace=core.config.folders.expanded().workspace)
    jobs.register("render", heavy)
    jobs.register("voice", voice)
    jobs.start()
    try:
        first, second = jobs.submit("render", {}), jobs.submit("render", {})
        spoken = jobs.submit("voice", {})
        wait_for(lambda: _state(core, spoken["id"]) == "done")
        assert order == ["voice"] and _state(core, second["id"]) == "queued"
        release.set()
        wait_for(lambda: _state(core, first["id"]) == _state(core, second["id"]) == "done")
    finally:
        release.set()
        jobs.stop()
