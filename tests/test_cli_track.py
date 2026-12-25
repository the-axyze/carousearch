"""`carousearch track` with FakeCarousell and a fake extractor: a temporary data folder, no network, no model
provider."""

import json
import re
import sys
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from carousearch import cli, storage
from carousearch.agent.extraction import FieldSpec
from carousearch.carousell.rate_limit import RateLimiter
from carousearch.config import DATABASE_FILE_NAME, TrackerSettings
from carousearch.language_models import ProviderKeys
from carousearch.market.listing_watch import ListingStatus
from carousearch.market.tracker_spec import TrackerSpec

from fake_carousell import FakeCarousell
from tracker_examples import WATCHED_CATEGORY, seed_watched_listings

NO_WAIT = ["--min-interval", "0", "--jitter", "0"]
TRACKER_MODEL = "openai:gpt-5-nano"
BLOCK_ID = re.compile(r'<listing id="(\d+)">')

SPEC_VALUES: dict[str, Any] = {
    "name": "test-tracker",
    "title": "Test tracker",
    "searches": [{"query": "test item"}],
    "limits": {"max_pages": 1},
    "fields": [
        {"name": "kind", "type": "enum", "enum_values": ["whole", "part"], "hint": "What the post offers."},
        {"name": "variant", "type": "enum", "enum_values": ["A", "B"], "hint": "The variant stated."},
    ],
    "keep": {"field": "kind", "values": ["whole"]},
    "group_by": ["variant"],
}
SPEC = TrackerSpec.model_validate(SPEC_VALUES)
WATCHED_SPEC = TrackerSpec.model_validate({**SPEC_VALUES, "searches": [], "watched_category": WATCHED_CATEGORY})
STATISTICS_HEADER = "computed_at,variant,listing_count,mean,minimum,p25,median,p75,maximum"


class FakeExtractor:
    """Answers every listing as a whole item of variant A."""

    model_name = TRACKER_MODEL

    async def extract_fields(self, specs: Sequence[FieldSpec], listing_blocks: Sequence[str]) -> list[dict[str, Any]]:
        return [{"listing_id": BLOCK_ID.search(block).group(1), "kind": "whole", "variant": "A"}
                for block in listing_blocks]


def client_factory_that_must_not_run(rate_limiter: RateLimiter) -> None:
    raise AssertionError("no Carousell client should be created")


def run_refresh(
    data_dir: Path, as_json: bool = False, carousell: FakeCarousell | None = None, spec: TrackerSpec = SPEC
) -> int:
    return cli.run_track_command(
        spec, TrackerSettings(model=TRACKER_MODEL), data_dir, (carousell or FakeCarousell()).client,
        RateLimiter(0, 0), as_json, sys.stdout, sys.stderr, extractor=FakeExtractor(),
    )


def stored_statistics(data_dir: Path) -> list[tuple]:
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        return connection.execute(
            "SELECT tracker_name, computed_at, level, group_1, listing_count, minimum FROM price_statistics"
        ).fetchall()


def write_spec(data_dir: Path) -> None:
    trackers_dir = data_dir / "trackers"
    trackers_dir.mkdir(parents=True, exist_ok=True)
    (trackers_dir / "test-tracker.json").write_text(json.dumps(SPEC_VALUES), encoding="utf-8")


def test_a_refresh_prints_the_refresh_line_the_ranges_and_the_cost(tmp_path: Path, capsys) -> None:
    carousell = FakeCarousell()

    exit_code = run_refresh(tmp_path, carousell=carousell)

    output = capsys.readouterr().out
    assert exit_code == 0
    assert re.search(r"^\d+ pages read, \d+ facts saved, 0 failed, 0 waiting$", output, re.MULTILINE)
    assert "\nTest tracker\n" in output
    assert re.search(r"^A  n=\d+  low S\$[\d,]+  median S\$[\d,]+  high S\$[\d,]+$", output, re.MULTILINE)
    assert "Cost (estimate): no model requests were made." in output
    assert any("/listing-detail/" in request.url.path for request in carousell.api_requests)


def test_a_refresh_with_json_parses(tmp_path: Path, capsys) -> None:
    exit_code = run_refresh(tmp_path, as_json=True)

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["name"] == "test-tracker"
    assert payload["sections"][0]["key"] == "A"


def test_report_only_makes_no_request_and_reads_stored_facts(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setenv("TRACKER_MODEL", TRACKER_MODEL)
    write_spec(tmp_path)
    run_refresh(tmp_path)
    capsys.readouterr()

    exit_code = cli.main(
        [*NO_WAIT, "--data-dir", str(tmp_path), "track", "--spec", "test-tracker", "--report-only", "--json"],
        client_factory=client_factory_that_must_not_run,
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["unread_count"] == 0
    assert payload["sections"][0]["key"] == "A"


def test_a_refresh_stores_the_statistics_and_writes_their_file(tmp_path: Path, capsys) -> None:
    run_refresh(tmp_path)

    path = tmp_path / "statistics" / "test-tracker.csv"
    [(tracker_name, computed_at, level, group, listing_count, _)] = stored_statistics(tmp_path)
    header, row = path.read_text(encoding="utf-8-sig").splitlines()
    assert (tracker_name, level, group) == ("test-tracker", 1, "A") and listing_count > 0
    assert header == STATISTICS_HEADER
    assert row.startswith(f"{computed_at},A,{listing_count},")
    assert capsys.readouterr().out.splitlines()[-1] == f"Wrote 1 price statistics groups to {path}"


def test_a_refresh_with_json_stores_and_writes_the_statistics_without_saying_so(tmp_path: Path, capsys) -> None:
    run_refresh(tmp_path, as_json=True)

    assert "price statistics groups" not in capsys.readouterr().out
    assert len(stored_statistics(tmp_path)) == 1
    assert (tmp_path / "statistics" / "test-tracker.csv").exists()


def test_report_only_stores_and_writes_no_statistics(tmp_path: Path) -> None:
    write_spec(tmp_path)

    cli.main(
        [*NO_WAIT, "--data-dir", str(tmp_path), "track", "--spec", "test-tracker", "--report-only"],
        client_factory=client_factory_that_must_not_run,
    )

    assert stored_statistics(tmp_path) == []
    assert not (tmp_path / "statistics").exists()


def test_a_watched_tracker_is_refreshed_without_a_carousell_request(tmp_path: Path, capsys) -> None:
    checked_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    with closing(storage.open_database(tmp_path / DATABASE_FILE_NAME)) as connection:
        seed_watched_listings(connection, ["1", "2"], checked_at)
        seed_watched_listings(connection, ["3"], checked_at, ListingStatus.SOLD)
    carousell = FakeCarousell()

    exit_code = run_refresh(tmp_path, carousell=carousell, spec=WATCHED_SPEC)

    output = capsys.readouterr().out
    assert exit_code == 0
    assert carousell.requests == []
    assert output.startswith("0 pages read, 2 facts saved, 0 failed, 0 waiting\n")
    assert [row[2:] for row in stored_statistics(tmp_path)] == [(1, "A", 2, 100.0)]


def test_report_only_reads_a_spec_file_path(tmp_path: Path, capsys) -> None:
    write_spec(tmp_path)

    exit_code = cli.main(
        [*NO_WAIT, "--data-dir", str(tmp_path), "track", "--spec", str(tmp_path / "trackers" / "test-tracker.json"),
         "--report-only"],
        client_factory=client_factory_that_must_not_run,
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert output.startswith("Test tracker\n0 of 0 listings")


def test_an_unknown_spec_name_is_a_usage_error(tmp_path: Path, capsys) -> None:
    exit_code = cli.main(
        [*NO_WAIT, "--data-dir", str(tmp_path), "track", "--spec", "no-such-tracker"],
        client_factory=client_factory_that_must_not_run,
    )

    assert exit_code == 2
    assert "could not read the tracker spec" in capsys.readouterr().err


def test_a_bare_name_must_match_the_spec_name(tmp_path: Path, capsys) -> None:
    (tmp_path / "trackers").mkdir()
    (tmp_path / "trackers" / "other-name.json").write_text(json.dumps(SPEC_VALUES), encoding="utf-8")

    exit_code = cli.main(
        [*NO_WAIT, "--data-dir", str(tmp_path), "track", "--spec", "other-name", "--report-only"],
        client_factory=client_factory_that_must_not_run,
    )

    assert exit_code == 2
    assert "its file must be named test-tracker.json" in capsys.readouterr().err


def test_an_explicit_path_is_not_checked_against_the_spec_name(tmp_path: Path, capsys) -> None:
    spec_path = tmp_path / "any-file-name.json"
    spec_path.write_text(json.dumps(SPEC_VALUES), encoding="utf-8")

    exit_code = cli.main(
        [*NO_WAIT, "--data-dir", str(tmp_path), "track", "--spec", str(spec_path), "--report-only"],
        client_factory=client_factory_that_must_not_run,
    )

    assert exit_code == 0
    assert capsys.readouterr().out.startswith("Test tracker\n")


@pytest.mark.parametrize(
    ("model", "variable"), [("anthropic:claude-haiku-5-5", "ANTHROPIC_API_KEY"), ("openai:gpt-5", "OPENAI_API_KEY")]
)
def test_a_missing_worker_key_is_a_usage_error(tmp_path: Path, capsys, model: str, variable: str) -> None:
    exit_code = cli.run_track_command(
        SPEC, TrackerSettings(model=model, keys=ProviderKeys()), tmp_path, client_factory_that_must_not_run,
        RateLimiter(0, 0), False, sys.stdout, sys.stderr,
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert f"error: {variable} not set; the model {model} needs it." in captured.err
    assert "TRACKER_MODEL" in captured.err
    assert "--model" not in captured.err and "--worker-model" not in captured.err
    assert len(captured.err.strip().splitlines()) == 1
