"""The web app's tracker jobs: the registry's bookkeeping, and (below) each job body run against FakeCarousell, a
FunctionModel and a temporary data folder. No network, no model calls."""

import asyncio
from datetime import UTC, datetime

import pytest

from carousearch.web.tracker_jobs import JobStage, TrackerJobRegistry, TrackerJobStopped

NOW = datetime(2026, 12, 1, 2, 5, tzinfo=UTC)


# --- the registry -------------------------------------------------------------------------------------------------


def test_one_job_at_a_time_and_only_the_newest_few_are_kept() -> None:
    registry = TrackerJobRegistry(limit=2)
    first = registry.start("first", "First", NOW)

    with pytest.raises(RuntimeError):
        registry.start("second", "Second", NOW)
    first.finish(NOW)
    second = registry.start("second", "Second", NOW)
    second.finish(NOW)
    third = registry.start("third", "Third", NOW)

    assert registry.active() is third
    assert registry.latest_for("first") is None and registry.latest_for("second") is second


def test_latest_for_gives_the_newest_job_of_that_tracker() -> None:
    registry = TrackerJobRegistry()
    older = registry.start("test-tracker", "Test tracker", NOW)
    older.finish(NOW)
    newer = registry.start("test-tracker", "Test tracker", NOW)

    assert registry.latest_for("test-tracker") is newer
    assert registry.latest_for("other") is None


def test_stages_and_reading_counts_until_the_job_is_stopped() -> None:
    job = TrackerJobRegistry().start("test-tracker", "Test tracker", NOW)

    job.begin_stage(JobStage.DRAFTING)
    assert job.stage == JobStage.DRAFTING
    job.record_reading(4, 9)
    assert (job.stage, job.pages_done, job.pages_total) == (JobStage.READING, 4, 9)

    job.stop_requested.set()
    with pytest.raises(TrackerJobStopped):
        job.begin_stage(JobStage.SEARCHING)
    with pytest.raises(TrackerJobStopped):
        job.record_reading(5, 9)


def test_stopping_the_registry_asks_every_job_to_stop() -> None:
    registry = TrackerJobRegistry()
    job = registry.start("test-tracker", "Test tracker", NOW)

    asyncio.run(registry.stop(grace_seconds=0))

    assert job.stop_requested.is_set()
