"""The tracker job routes and the job on the /prices pages, through FastAPI's TestClient over FakeCarousell, a
scripted tracker model and a temporary data folder. No network, no model calls."""

import json
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from carousearch.config import ScreeningSettings
from carousearch.web.app import WebSettings, create_app
from carousearch.web.price_view_models import (
    JOB_RUNNING_MESSAGE,
    NOT_IN_DEMO_MESSAGE,
    TITLE_PROBLEM_MESSAGE,
    UNKNOWN_TEMPLATE_MESSAGE,
)
from carousearch.web.prompt_view_models import DETAIL_WAITING_TEXT, SEARCH_WAITING_TEXT
from carousearch.web.services import WebServices
from carousearch.web.view_models import RATE_LIMITED_MESSAGE, ErrorMessage

from fake_carousell import SEARCH_PATH, FakeCarousell
from tracker_examples import (
    NOW,
    TEMPLATE_VALUES,
    WATCHED_CATEGORY,
    TrackerModel,
    blocked_response,
    drafted_fields,
    empty_search_response,
    seed_template,
    tracker_services,
)

FROM_THE_PAGE = {"HX-Request": "true"}
TEMPLATE_FACTS = {"kind": "whole", "variant": "A", "expiry": "2029-01-01"}
ADDED_FACTS = {"kind": "whole", "variant": "C", "expiry": "2029-01-01"}


def open_client(services: WebServices) -> TestClient:
    settings = WebSettings(data_dir=Path("unused"), screening=ScreeningSettings())
    return TestClient(create_app(settings, services_factory=lambda: services))


def services_for(
    data_dir: Path, carousell: FakeCarousell | None = None, facts: dict = TEMPLATE_FACTS, **changes: Any
) -> WebServices:
    seed_template(data_dir)
    model = TrackerModel(drafted_fields(), facts)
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


# --- Add ----------------------------------------------------------------------------------------------------------


def add(client: TestClient, title: str, like: str = "test-tracker") -> httpx.Response:
    return client.post("/prices", data={"title": title, "like": like}, headers=FROM_THE_PAGE)


def test_the_list_page_has_the_add_form_with_each_tracker_to_copy(tmp_path: Path) -> None:
    with open_client(services_for(tmp_path)) as client:
        page = client.get("/prices").text

    assert 'hx-post="/prices"' in page and "New tracker's name" in page
    assert '<option value="test-tracker">Test tracker</option>' in page


def test_an_add_makes_the_new_tracker_and_its_page_shows_it(tmp_path: Path) -> None:
    services = services_for(tmp_path, facts=ADDED_FACTS)

    with open_client(services) as client:
        response = add(client, "Other item 2")
        wait_for_job(client, "other-item-2")
        page = client.get("/prices/other-item-2").text

    assert response.headers["HX-Redirect"] == "/prices/other-item-2"
    assert (tmp_path / "trackers" / "other-item-2.json").exists()
    assert "Other item 2" in page and "prices-counts" in page and "prices-bar-row" in page


def test_adding_an_existing_name_goes_to_its_page_without_a_job(tmp_path: Path) -> None:
    carousell = FakeCarousell()
    services = services_for(tmp_path, carousell)

    with open_client(services) as client:
        response = add(client, "Test  tracker")

    assert response.headers["HX-Redirect"] == "/prices/test-tracker"
    assert services.tracker_jobs.latest_for("test-tracker") is None and carousell.requests == []


def test_a_bad_title_or_an_unknown_template_is_refused(tmp_path: Path) -> None:
    services = services_for(tmp_path)

    with open_client(services) as client:
        bad_titles = [add(client, title) for title in ("", "!!!", "a" * 61)]
        unknown_template = add(client, "Other item 2", like="nope")

    assert all(response.status_code == 422 for response in bad_titles)
    assert all(TITLE_PROBLEM_MESSAGE.text in response.text for response in bad_titles)
    assert unknown_template.status_code == 422 and UNKNOWN_TEMPLATE_MESSAGE.text in unknown_template.text
    assert services.tracker_jobs.active() is None


def test_a_tracker_over_a_watched_category_cannot_be_the_template(tmp_path: Path) -> None:
    services = services_for(tmp_path)
    values = {**TEMPLATE_VALUES, "name": "watched-tracker", "searches": [], "watched_category": WATCHED_CATEGORY}
    (tmp_path / "trackers" / "watched-tracker.json").write_text(json.dumps(values), encoding="utf-8")

    with open_client(services) as client:
        response = add(client, "Other item 2", like="watched-tracker")

    assert response.status_code == 422 and UNKNOWN_TEMPLATE_MESSAGE.text in response.text
    assert services.tracker_jobs.active() is None and services.tracker_jobs.latest_for("other-item-2") is None


def test_an_add_with_no_listings_says_so_and_saves_nothing(tmp_path: Path) -> None:
    services = services_for(tmp_path, FakeCarousell(page_responses={None: empty_search_response()}))

    with open_client(services) as client:
        add(client, "Other item 2")
        wait_for_job(client, "other-item-2")
        page = client.get("/prices/other-item-2").text

    assert "No listings found. Nothing saved." in page
    assert not (tmp_path / "trackers" / "other-item-2.json").exists()


def test_in_public_demo_mode_add_is_not_offered_and_refused(tmp_path: Path) -> None:
    services = services_for(tmp_path, public_demo=True)

    with open_client(services) as client:
        page = client.get("/prices").text
        response = add(client, "Other item 2")

    assert 'hx-post="/prices"' not in page
    assert response.status_code == 403 and services.tracker_jobs.active() is None


def test_without_the_models_key_add_is_replaced_by_a_note_and_refused(tmp_path: Path) -> None:
    services = services_for(tmp_path, tracker_missing_key="OPENAI_API_KEY")

    with open_client(services) as client:
        page = client.get("/prices").text
        response = add(client, "Other item 2")

    assert 'hx-post="/prices"' not in page and "Add and Refresh need OPENAI_API_KEY in .env" in page
    assert response.status_code == 409 and services.tracker_jobs.active() is None


def test_without_trackers_there_is_no_add_form(tmp_path: Path) -> None:
    services = tracker_services(tmp_path, FakeCarousell(), TrackerModel(drafted_fields(), ADDED_FACTS))

    with open_client(services) as client:
        page = client.get("/prices").text

    assert 'hx-post="/prices"' not in page and "No price trackers yet." in page


def test_an_add_is_refused_while_a_job_runs(tmp_path: Path) -> None:
    services = services_for(tmp_path)
    running = services.tracker_jobs.start("test-tracker", "Test tracker", NOW)

    with open_client(services) as client:
        response = add(client, "Other item 2")

    assert response.status_code == 409 and JOB_RUNNING_MESSAGE.text in response.text
    assert services.tracker_jobs.active() is running


# --- searches while a job runs ------------------------------------------------------------------------------------


def test_searches_and_details_wait_while_a_job_runs(tmp_path: Path) -> None:
    carousell = FakeCarousell()
    services = services_for(tmp_path, carousell)
    job = services.tracker_jobs.start("test-tracker", "Test tracker", NOW)

    with open_client(services) as client:
        page = client.get("/?q=test+item").text
        results = client.get("/results?q=test+item").text
        detail = client.get("/listing/300").text
        searches_while_running = [request for request in carousell.api_requests if request.url.path == SEARCH_PATH]
        job.finish(NOW)
        after = client.get("/results?q=test+item").text

    assert SEARCH_WAITING_TEXT in page and SEARCH_WAITING_TEXT in results and 'hx-trigger="every 2s"' in results
    assert DETAIL_WAITING_TEXT in detail
    assert searches_while_running == []
    assert SEARCH_WAITING_TEXT not in after
    assert any(request.url.path == SEARCH_PATH for request in carousell.api_requests)
