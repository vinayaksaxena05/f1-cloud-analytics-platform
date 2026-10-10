from __future__ import annotations

import pytest

from etl.parsing import parse_bool, parse_duration, parse_int
from etl.schemas import LAPS_CONTRACT, RESULTS_CONTRACT, WEATHER_CONTRACT
from etl.validation import check_unique, validate_curated, validate_raw_file

from conftest import SAMPLE_DATA

MAX = 20 * 1024 * 1024


@pytest.mark.parametrize("text, seconds", [
    ("0 days 00:01:31.677000", 91.677),
    ("0 days 01:26:07.469000", 5167.469),
    ("1 days 00:00:00", 86400.0),
    ("0 days 00:00:12.5", 12.5),
])
def test_parse_duration(text, seconds):
    assert parse_duration(text) == pytest.approx(seconds)


@pytest.mark.parametrize("null", ["", "nan", "NaT", "None", None])
def test_null_markers_are_none(null):
    assert parse_duration(null) is None
    assert parse_int(null) is None
    assert parse_bool(null) is None


@pytest.mark.parametrize("bad", ["91.6", "00:01:31", "abc"])
def test_parse_duration_rejects_malformed(bad):
    with pytest.raises(ValueError):
        parse_duration(bad)


def test_parse_int_accepts_float_text_but_not_fractions():
    assert parse_int("12.0") == 12
    with pytest.raises(ValueError):
        parse_int("12.5")


def test_real_sample_files_pass_their_contracts():
    for contract in (LAPS_CONTRACT, RESULTS_CONTRACT, WEATHER_CONTRACT):
        content = (SAMPLE_DATA / "2025" / "abu_dhabi" / contract.name).read_bytes()
        report, rows = validate_raw_file(contract, content, MAX)
        assert report.ok, report.errors
        assert len(rows) == report.row_count > 0


def _results_csv(rows: list[str], header: str | None = None) -> bytes:
    header = header or "DriverNumber,Abbreviation,FullName,TeamName,Position,ClassifiedPosition,GridPosition,Status,Points,Laps"
    return ("\n".join([header, *rows]) + "\n").encode()


GOOD_RESULT_ROWS = [f"{n},D{n:02d},Driver {n},Team {n % 5},{n}.0,{n},{n}.0,Finished,{max(0, 26 - n)}.0,58.0"
                    for n in range(1, 21)]


def test_missing_required_column_rejected():
    content = _results_csv([], header="DriverNumber,Abbreviation,FullName,TeamName")
    report, rows = validate_raw_file(RESULTS_CONTRACT, content, MAX)
    assert not report.ok and "missing required columns" in report.errors[0] and rows == []


def test_unparseable_values_rejected_with_examples():
    rows = GOOD_RESULT_ROWS.copy()
    rows[3] = rows[3].replace(",Finished,", ",Finished,").replace(",58.0", ",fifty")
    report, _ = validate_raw_file(RESULTS_CONTRACT, _results_csv(rows), MAX)
    assert not report.ok
    assert any("'Laps'" in error and "fifty" in error for error in report.errors)


def test_null_ratio_over_budget_rejected():
    broken =[r.replace(f"Team {i % 5}", "") for i, r in enumerate(GOOD_RESULT_ROWS, start=1)]
    report, _ = validate_raw_file(RESULTS_CONTRACT, _results_csv(broken), MAX)
    assert any("TeamName" in error and "null ratio" in error for error in report.errors)


def test_row_count_bounds_and_empty_and_oversize():
    report, _ = validate_raw_file(RESULTS_CONTRACT, _results_csv(GOOD_RESULT_ROWS[:3]), MAX)
    assert any("row count 3" in error for error in report.errors)
    report, _ = validate_raw_file(RESULTS_CONTRACT, b"", MAX)
    assert report.errors == ["file is empty"]
    report, _ = validate_raw_file(RESULTS_CONTRACT, _results_csv(GOOD_RESULT_ROWS), max_bytes=100)
    assert "exceeds limit" in report.errors[0]


def test_bom_is_tolerated():
    report, _ = validate_raw_file(RESULTS_CONTRACT, b"\xef\xbb\xbf" + _results_csv(GOOD_RESULT_ROWS), MAX)
    assert report.ok, report.errors


def test_duplicate_keys_detected():
    rows = [{"a": 1, "b": 2}, {"a": 1, "b": 2}, {"a": 1, "b": 3}]
    assert check_unique(rows, ("a", "b"), "t")
    assert not check_unique(rows[1:], ("a", "b"), "t")


def test_curated_validation_catches_nulls_and_duplicates():
    row = {"season": 2025, "round": 1, "race_id": "x", "weather_samples": None,
           "air_temp_avg_c": 1.0, "track_temp_avg_c": 1.0, "track_temp_max_c": 1.0,
           "humidity_avg_pct": 1.0, "wind_speed_avg_ms": 1.0, "rainfall_observed": False}
    errors = validate_curated("race_conditions", [row, dict(row)])
    assert any("non-nullable" in error for error in errors)
    assert any("duplicate" in error for error in errors)
