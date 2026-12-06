"""The worker maps sync outcomes to its schedule: the backfill job stops once history is in."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from garminizer import worker
from garminizer.config import Settings
from garminizer.sync import service
from garminizer.sync.engine import RunSummary


class _Scheduler:
    def __init__(self) -> None:
        self.removed: list[str] = []

    def remove_job(self, job_id: str) -> None:
        self.removed.append(job_id)


def _summary(done: bool) -> RunSummary:
    return RunSummary(
        run_id=1, kind="backfill", status="ok", requests=3, items_written=9, errors=0,
        message=None, done=done,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("outcome", "stops"),
    [
        (service.Ran(_summary(done=True)), True),
        (service.Ran(_summary(done=False)), False),
        (service.Skipped("complete", "backfill complete"), True),
        (service.Skipped("not_connected", service.NOT_CONNECTED), False),
        (service.Busy("a Garmin sync is already running"), False),
        (service.Failed("the saved Garmin tokens were rejected or expired"), False),
    ],
)
def test_backfill_job_stops_only_when_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: service.Outcome, stops: bool
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_start(kind: str, deps: service.SyncDeps, **kwargs: Any) -> service.Outcome:
        calls.append({"kind": kind, **kwargs})
        return outcome

    monkeypatch.setattr(service, "start", fake_start)
    deps = service.SyncDeps(lambda: None, Settings(data_dir=tmp_path, _env_file=None))  # type: ignore[arg-type, return-value]
    scheduler = _Scheduler()
    worker.job_backfill(deps, scheduler)
    assert calls == [
        {"kind": "backfill", "budget_s": worker.BACKFILL_BUDGET_S, "skip_if_complete": True}
    ]
    assert scheduler.removed == (["backfill"] if stops else [])


def test_jobs_survive_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> service.Outcome:
        raise RuntimeError("database gone")

    monkeypatch.setattr(service, "start", boom)
    deps = service.SyncDeps(lambda: None, Settings(data_dir=tmp_path, _env_file=None))  # type: ignore[arg-type, return-value]
    scheduler = _Scheduler()
    worker.job_incremental(deps)
    worker.job_backfill(deps, scheduler)
    assert scheduler.removed == []


def test_quick_job_runs_the_quick_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kinds: list[str] = []

    def fake_start(kind: str, deps: service.SyncDeps, **kwargs: Any) -> service.Outcome:
        kinds.append(kind)
        return service.Skipped("not_connected", service.NOT_CONNECTED)

    monkeypatch.setattr(service, "start", fake_start)
    deps = service.SyncDeps(lambda: None, Settings(data_dir=tmp_path, _env_file=None))  # type: ignore[arg-type, return-value]
    worker.job_quick(deps)
    assert kinds == ["quick"]


@pytest.mark.parametrize(("minutes", "scheduled"), [(60.0, True), (0.0, False)])
def test_quick_job_is_scheduled_hourly_unless_turned_off(
    tmp_path: Path, minutes: float, scheduled: bool
) -> None:
    settings = Settings(data_dir=tmp_path, quick_sync_minutes=minutes, tz="UTC", _env_file=None)
    deps = service.SyncDeps(lambda: None, settings)  # type: ignore[arg-type, return-value]
    jobs = {j.id: j for j in worker.build_scheduler(settings, deps).get_jobs()}
    assert {"incremental", "backfill", "backup"} <= set(jobs)
    assert ("quick" in jobs) is scheduled
    if scheduled:
        assert jobs["quick"].trigger.interval.total_seconds() == 3600


def test_jobs_missed_while_asleep_run_once_on_waking(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path, tz="UTC", _env_file=None)
    deps = service.SyncDeps(lambda: None, settings)  # type: ignore[arg-type, return-value]
    jobs = worker.build_scheduler(settings, deps).get_jobs()
    assert {j.id for j in jobs} >= {"incremental", "quick", "backfill", "backup"}
    for job in jobs:  # no grace limit: a late job runs instead of waiting for its next slot
        assert (job.id, job.misfire_grace_time, job.coalesce) == (job.id, None, True)
