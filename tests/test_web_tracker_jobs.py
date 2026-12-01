"""The web app's tracker jobs: the registry's bookkeeping, and (below) each job body run against FakeCarousell, a
FunctionModel and a temporary data folder. No network, no model calls."""

import asyncio
import json
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from carousearch import storage
from carousearch.config import DATABASE_FILE_NAME, DEFAULT_TRACKER_MODEL
from carousearch.market.facts import fields_key
from carousearch.market.tracker import load_tracked_listings
from carousearch.market.tracker_creation import FIELDS_DID_NOT_FIT_TEXT, NO_LISTINGS_TEXT
from carousearch.market.tracker_spec import load_tracker_spec
from carousearch.web.services import WebServices
from carousearch.web.tracker_jobs import (
    JOB_FAILED_MESSAGE,
    STOPPED_MESSAGE,
    JobStage,
    TrackerJob,
    TrackerJobRegistry,
    TrackerJobStopped,
    add_tracker_body,
    refresh_tracker_body,
    run_job,
)
from carousearch.web.view_models import RATE_LIMITED_MESSAGE, ErrorMessage

from fake_carousell import FakeCarousell
from tracker_examples import (
    NOW,
    TEMPLATE,
    TEMPLATE_VALUES,
    TrackerModel,
    blocked_response,
    drafted_fields,
    empty_search_response,
    tracker_services,
)

ADDED_FACTS = {"kind": "whole", "variant": "C", "expiry": "2029-01-01"}
TEMPLATE_FACTS = {"kind": "whole", "variant": "A", "expiry": "2029-01-01"}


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


# --- the job bodies -----------------------------------------------------------------------------------------------


def write_template(data_dir: Path) -> None:
    (data_dir / "trackers").mkdir(parents=True)
    (data_dir / "trackers" / "test-tracker.json").write_text(json.dumps(TEMPLATE_VALUES), encoding="utf-8")


def run_add(services: WebServices) -> TrackerJob:
    job = services.tracker_jobs.start("other-item-2", "Other item 2", NOW)
    asyncio.run(run_job(job, services, lambda: add_tracker_body(job, services, TEMPLATE)))
    return job


def add_job_setup(tmp_path: Path, carousell: FakeCarousell | None = None, **model_options: Any):
    write_template(tmp_path)
    carousell = carousell or FakeCarousell()
    model = TrackerModel(drafted_fields(), ADDED_FACTS, **model_options)
    return tracker_services(tmp_path, carousell, model), carousell, model


def new_spec_path(data_dir: Path) -> Path:
    return data_dir / "trackers" / "other-item-2.json"


def test_an_add_job_saves_the_new_tracker_and_reads_its_listings(tmp_path: Path) -> None:
    services, _, _ = add_job_setup(tmp_path)

    job = run_add(services)

    assert not job.running and job.error is None
    spec = load_tracker_spec(new_spec_path(tmp_path))
    assert spec.searches[0].query == "other item 2" and spec.fields[1].enum_values == ["C", "D"]
    with closing(storage.open_database(tmp_path / DATABASE_FILE_NAME)) as connection:
        tracked = load_tracked_listings(connection, spec, fields_key(spec.fields, DEFAULT_TRACKER_MODEL))
        harvest_runs = connection.execute("SELECT COUNT(*) FROM harvest_runs").fetchone()[0]
    assert tracked and all(listing.facts == ADDED_FACTS for listing in tracked)
    assert harvest_runs == 1  # the refresh reused the add's harvest


def test_a_refresh_job_stores_facts_under_the_templates_key(tmp_path: Path) -> None:
    write_template(tmp_path)
    services = tracker_services(tmp_path, FakeCarousell(), TrackerModel(drafted_fields(), TEMPLATE_FACTS))
    job = services.tracker_jobs.start("test-tracker", "Test tracker", NOW)

    asyncio.run(run_job(job, services, lambda: refresh_tracker_body(job, services, TEMPLATE)))

    assert not job.running and job.error is None
    with closing(storage.open_database(tmp_path / DATABASE_FILE_NAME)) as connection:
        tracked = load_tracked_listings(connection, TEMPLATE, fields_key(TEMPLATE.fields, DEFAULT_TRACKER_MODEL))
    assert tracked and all(listing.facts == TEMPLATE_FACTS for listing in tracked)


def test_no_listings_fails_the_job_and_saves_nothing(tmp_path: Path) -> None:
    services, _, model = add_job_setup(tmp_path, FakeCarousell(page_responses={None: empty_search_response()}))

    job = run_add(services)

    assert job.error == ErrorMessage(NO_LISTINGS_TEXT)
    assert not new_spec_path(tmp_path).exists() and model.calls == []


def test_a_draft_that_does_not_fit_fails_the_job_and_saves_nothing(tmp_path: Path) -> None:
    write_template(tmp_path)
    renamed = drafted_fields(kind={"name": "sort", "type": "enum", "enum_values": ["whole"], "hint": "Renamed."})
    services = tracker_services(tmp_path, FakeCarousell(), TrackerModel(renamed, ADDED_FACTS))

    job = run_add(services)

    assert job.error == ErrorMessage(FIELDS_DID_NOT_FIT_TEXT)
    assert not new_spec_path(tmp_path).exists()


def test_a_blocked_search_fails_the_job_at_once(tmp_path: Path) -> None:
    carousell = FakeCarousell(api_responses=[blocked_response(), blocked_response()])
    services, _, _ = add_job_setup(tmp_path, carousell)

    job = run_add(services)

    assert job.error == RATE_LIMITED_MESSAGE
    assert not new_spec_path(tmp_path).exists()
    assert len(carousell.api_requests) == 2  # the search and the client's one retry after re-bootstrapping


def test_a_model_failure_fails_the_job_and_saves_nothing(tmp_path: Path) -> None:
    services, _, _ = add_job_setup(tmp_path, fail_draft=True)

    job = run_add(services)

    assert job.error == JOB_FAILED_MESSAGE
    assert not new_spec_path(tmp_path).exists()


def test_a_job_stopped_before_it_runs_makes_no_request(tmp_path: Path) -> None:
    services, carousell, _ = add_job_setup(tmp_path)
    job = services.tracker_jobs.start("other-item-2", "Other item 2", NOW)
    job.stop_requested.set()

    asyncio.run(run_job(job, services, lambda: add_tracker_body(job, services, TEMPLATE)))

    assert job.error == STOPPED_MESSAGE
    assert carousell.requests == []


def test_the_job_holds_the_turn(tmp_path: Path) -> None:
    services, _, _ = add_job_setup(tmp_path)
    job = services.tracker_jobs.start("other-item-2", "Other item 2", NOW)
    seen: list[bool] = []

    async def body() -> None:
        seen.append(services.turn.locked())

    asyncio.run(run_job(job, services, body))

    assert seen == [True] and not job.running and job.error is None
