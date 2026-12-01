"""The tracker job routes and the job on the /prices pages, through FastAPI's TestClient over FakeCarousell, a
scripted tracker model and a temporary data folder. No network, no model calls."""

import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from carousearch.config import ScreeningSettings
from carousearch.web.app import WebSettings, create_app
from carousearch.web.price_view_models import JOB_RUNNING_MESSAGE, NOT_IN_DEMO_MESSAGE
from carousearch.web.services import WebServices
from carousearch.web.view_models import RATE_LIMITED_MESSAGE, ErrorMessage

from fake_carousell import FakeCarousell
from tracker_examples import NOW, TrackerModel, blocked_response, drafted_fields, seed_template, tracker_services

FROM_THE_PAGE = {"HX-Request": "true"}
TEMPLATE_FACTS = {"kind": "whole", "variant": "A", "expiry": "2029-01-01"}


def open_client(services: WebServices) -> TestClient:
    settings = WebSettings(data_dir=Path("unused"), screening=ScreeningSettings())
    return TestClient(create_app(settings, services_factory=lambda: services))


def services_for(data_dir: Path, carousell: FakeCarousell | None = None, **changes: Any) -> WebServices:
    seed_template(data_dir)
    model = TrackerModel(drafted_fields(), TEMPLATE_FACTS)
    return tracker_services(data_dir, carousell or FakeCarousell(), model, **changes)


def wait_for_job(client: TestClient, name: str) -> httpx.Response:
    for _ in range(200):
        response = client.get(f"/prices/{name}/job")
        if response.headers.get("HX-Refresh") == "true" or "hx-trigger" not in response.text:
            return response
        time.sleep(0.02)
    raise AssertionError("the job never finished")


def refresh(client: TestClient) -> httpx.Response:
    return client.post("/prices/test-tracker/refresh", headers=FROM_THE_PAGE)


# --- Refresh and the job's progress -------------------------------------------------------------------------------


def test_a_refresh_runs_and_the_page_then_shows_the_bars(tmp_path: Path) -> None:
    services = services_for(tmp_path)

    with open_client(services) as client:
        response = refresh(client)
        finished = wait_for_job(client, "test-tracker")
        page = client.get("/prices/test-tracker").text

    assert response.status_code == 200 and response.headers["HX-Redirect"] == "/prices/test-tracker"
    assert finished.headers.get("HX-Refresh") == "true"
    assert "prices-bar-row" in page and "tracker-job" not in page


def test_a_running_job_shows_its_progress_and_hides_refresh(tmp_path: Path) -> None:
    services = services_for(tmp_path)
    services.tracker_jobs.start("test-tracker", "Test tracker", NOW)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker").text
        partial = client.get("/prices/test-tracker/job").text

    assert "Waiting" in page and 'hx-get="/prices/test-tracker/job"' in page and ">Refresh<" not in page
    assert "Waiting" in partial and "hx-trigger" in partial


def test_a_failed_job_shows_its_message_and_offers_refresh_again(tmp_path: Path) -> None:
    services = services_for(tmp_path)
    job = services.tracker_jobs.start("test-tracker", "Test tracker", NOW)
    job.fail(ErrorMessage("No listings found. Nothing saved."), NOW)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker").text

    assert "No listings found. Nothing saved." in page
    assert "hx-trigger" not in page and ">Refresh<" in page


def test_a_tracker_being_added_shows_the_jobs_title(tmp_path: Path) -> None:
    services = services_for(tmp_path)
    services.tracker_jobs.start("other-item-2", "Other item 2", NOW)

    with open_client(services) as client:
        response = client.get("/prices/other-item-2")

    assert response.status_code == 200
    assert "Other item 2" in response.text and "prices-counts" not in response.text


def test_polling_without_a_job_reloads_the_page(tmp_path: Path) -> None:
    with open_client(services_for(tmp_path)) as client:
        response = client.get("/prices/nope/job")

    assert response.headers.get("HX-Refresh") == "true"


def test_a_refresh_needs_the_pages_own_request(tmp_path: Path) -> None:
    services = services_for(tmp_path)

    with open_client(services) as client:
        response = client.post("/prices/test-tracker/refresh")

    assert response.status_code == 403 and services.tracker_jobs.active() is None


def test_in_public_demo_mode_refresh_is_not_offered_and_refused(tmp_path: Path) -> None:
    services = services_for(tmp_path, public_demo=True)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker").text
        response = refresh(client)

    assert ">Refresh<" not in page
    assert response.status_code == 403 and NOT_IN_DEMO_MESSAGE.text in response.text
    assert services.tracker_jobs.active() is None


def test_without_the_models_key_refresh_is_replaced_by_a_note_and_refused(tmp_path: Path) -> None:
    services = services_for(tmp_path, tracker_missing_key="OPENAI_API_KEY")

    with open_client(services) as client:
        page = client.get("/prices/test-tracker").text
        response = refresh(client)

    assert ">Refresh<" not in page and "Add and Refresh need OPENAI_API_KEY in .env" in page
    assert response.status_code == 409 and services.tracker_jobs.active() is None


def test_a_refresh_is_refused_while_a_job_runs(tmp_path: Path) -> None:
    services = services_for(tmp_path)
    running = services.tracker_jobs.start("other-item-2", "Other item 2", NOW)

    with open_client(services) as client:
        response = refresh(client)

    assert response.status_code == 409 and JOB_RUNNING_MESSAGE.text in response.text
    assert services.tracker_jobs.active() is running


def test_refreshing_an_unknown_tracker_is_404(tmp_path: Path) -> None:
    services = services_for(tmp_path)

    with open_client(services) as client:
        response = client.post("/prices/nope/refresh", headers=FROM_THE_PAGE)

    assert response.status_code == 404 and services.tracker_jobs.active() is None


def test_a_blocked_refresh_shows_the_calm_message(tmp_path: Path) -> None:
    services = services_for(tmp_path, FakeCarousell(api_responses=[blocked_response(), blocked_response()]))

    with open_client(services) as client:
        refresh(client)
        finished = wait_for_job(client, "test-tracker")
        page = client.get("/prices/test-tracker").text

    assert RATE_LIMITED_MESSAGE.text in finished.text and RATE_LIMITED_MESSAGE.text in page
