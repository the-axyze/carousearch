"""The `scrape` command through `cli.main`, with queued Carousell answers and a temporary data folder."""

import csv
from pathlib import Path

from carousearch import cli
from carousearch.market.scrape_export import CHANGE_COLUMNS, FIXED_COLUMNS

from fake_carousell import FakeCarousell
from scrape_examples import blocked_responses, count_response, detail_response, walk_response


def run_scrape(arguments: list[str], carousell: FakeCarousell, data_dir: Path) -> int:
    no_wait = ["--min-interval", "0", "--jitter", "0"]
    return cli.main([*no_wait, "--data-dir", str(data_dir), "scrape", *arguments], client_factory=carousell.client)


def small_category() -> FakeCarousell:
    return FakeCarousell([count_response(2), walk_response(["1", "2"]), detail_response("1"), detail_response("2")])


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def test_a_small_category_end_to_end(tmp_path: Path, capsys) -> None:
    exit_code = run_scrape(["1234"], small_category(), tmp_path)

    captured = capsys.readouterr()
    csv_path = tmp_path / "scrapes" / "category-1234.csv"
    changes_path = tmp_path / "scrapes" / "category-1234-changes.csv"
    assert exit_code == cli.EXIT_OK
    assert captured.out.splitlines() == [
        "Category 1234",
        "Price band            Reported  Collected",
        "S$0 and up                   2          2",
        "Total                        2          2",
        "Listings: 2 collected of 2 reported, complete, every band matches",
        "Details: 2 fetched, 0 already stored, 0 failed",
        "Changes since the last run",
        "New                  2",
        f"Wrote 2 listings to {csv_path}",
        f"Wrote 2 changes to {changes_path}",
    ]
    assert captured.err.splitlines() == ["2 listings to check; fetching their pages"]
    rows = read_csv(csv_path)
    assert list(rows[0]) == list(FIXED_COLUMNS)
    assert [(row["listing_id"], row["status"]) for row in rows] == [("1", "open"), ("2", "open")]
    changes = read_csv(changes_path)
    assert list(changes[0]) == [*CHANGE_COLUMNS, *FIXED_COLUMNS]
    assert [(row["listing_id"], row["change"], row["new_value"]) for row in changes] == [
        ("1", "new", "open"), ("2", "new", "open"),
    ]


def test_progress_is_printed_every_so_many_details(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setattr(cli, "DETAILS_PER_PROGRESS_LINE", 2)

    run_scrape(["1234"], small_category(), tmp_path)

    assert capsys.readouterr().err.splitlines()[-1] == "2 of 2 details done"


def test_the_output_option_names_the_csv_file(tmp_path: Path, capsys) -> None:
    csv_path = tmp_path / "elsewhere" / "listings.csv"

    assert run_scrape(["1234", "--output", str(csv_path)], small_category(), tmp_path) == cli.EXIT_OK

    assert len(read_csv(csv_path)) == 2
    assert len(read_csv(csv_path.with_name("listings-changes.csv"))) == 2
    assert not (tmp_path / "scrapes").exists()


def test_a_listing_without_a_stored_detail_is_left_out_of_the_csv(tmp_path: Path, capsys) -> None:
    missing_listing = detail_response("2")
    missing_listing.status_code = 404
    carousell = FakeCarousell([count_response(2), walk_response(["1", "2"]), detail_response("1"), missing_listing])

    assert run_scrape(["1234"], carousell, tmp_path) == cli.EXIT_OK

    assert "1 failed (2)" in capsys.readouterr().out
    assert [row["listing_id"] for row in read_csv(tmp_path / "scrapes" / "category-1234.csv")] == ["1"]


def test_a_category_that_is_not_a_number_is_a_usage_error(tmp_path: Path, capsys) -> None:
    carousell = FakeCarousell()

    assert run_scrape(["some-name"], carousell, tmp_path) == cli.EXIT_USAGE_ERROR

    assert "category must be a numeric Carousell collection id" in capsys.readouterr().err
    assert carousell.requests == []


def test_a_second_identical_run_fetches_no_detail_and_finds_no_change(tmp_path: Path, capsys) -> None:
    run_scrape(["1234"], small_category(), tmp_path)
    second = FakeCarousell([count_response(2), walk_response(["1", "2"])])

    assert run_scrape(["1234"], second, tmp_path) == cli.EXIT_OK

    assert len(second.api_requests) == 2  # the count and the walk
    report = capsys.readouterr().out
    assert "Details: 0 fetched, 2 already stored, 0 failed" in report
    assert "Changes since the last run: none" in report
    changes_text = (tmp_path / "scrapes" / "category-1234-changes.csv").read_text(encoding="utf-8-sig")
    assert changes_text.splitlines() == [",".join([*CHANGE_COLUMNS, *FIXED_COLUMNS])]


def test_a_sold_listing_stays_in_the_main_file(tmp_path: Path, capsys) -> None:
    run_scrape(["1234"], small_category(), tmp_path)
    second = FakeCarousell([count_response(1), walk_response(["1"]), detail_response("2", status="S")])

    assert run_scrape(["1234"], second, tmp_path) == cli.EXIT_OK

    report = capsys.readouterr().out
    assert "1 listings out of the search checked" in report
    assert "Now sold             1" in report
    rows = read_csv(tmp_path / "scrapes" / "category-1234.csv")
    assert [(row["listing_id"], row["status"]) for row in rows] == [("1", "open"), ("2", "sold")]
    [change] = read_csv(tmp_path / "scrapes" / "category-1234-changes.csv")
    assert (change["listing_id"], change["change"], change["old_value"], change["new_value"]) == (
        "2", "status_changed", "open", "sold",
    )


def test_a_challenge_stops_the_command(tmp_path: Path, capsys) -> None:
    carousell = FakeCarousell(blocked_responses())

    assert run_scrape(["1234"], carousell, tmp_path) == cli.EXIT_FAILURE

    assert "error: CarousellBlockedError: Cloudflare challenge" in capsys.readouterr().err
    assert not (tmp_path / "scrapes").exists()
