"""`carousearch track` with FakeCarousell and a fake extractor: a temporary data folder, no network, no model
provider."""

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from carousearch import cli
from carousearch.agent.extraction import FieldSpec
from carousearch.carousell.rate_limit import RateLimiter
from carousearch.config import TrackerSettings
from carousearch.language_models import ProviderKeys
from carousearch.market.tracker_spec import TrackerSpec

from fake_carousell import FakeCarousell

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


class FakeExtractor:
    """Answers every listing as a whole item of variant A."""

    model_name = TRACKER_MODEL

    async def extract_fields(self, specs: Sequence[FieldSpec], listing_blocks: Sequence[str]) -> list[dict[str, Any]]:
        return [{"listing_id": BLOCK_ID.search(block).group(1), "kind": "whole", "variant": "A"}
                for block in listing_blocks]


def client_factory_that_must_not_run(rate_limiter: RateLimiter) -> None:
    raise AssertionError("no Carousell client should be created")


def run_refresh(data_dir: Path, as_json: bool = False, carousell: FakeCarousell | None = None) -> int:
    return cli.run_track_command(
        SPEC, TrackerSettings(model=TRACKER_MODEL), data_dir, (carousell or FakeCarousell()).client,
        RateLimiter(0, 0), as_json, sys.stdout, sys.stderr, extractor=FakeExtractor(),
    )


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
