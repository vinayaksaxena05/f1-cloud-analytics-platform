"""End-to-end pipeline behaviour on the local backend with real sample data."""

from __future__ import annotations

import csv
import io
import json

import pytest

from etl import lake
from etl.pipeline import process_race
from etl.retry import TransientError
from etl.schemas import CURATED_SCHEMAS
from etl.status import FAILED, REJECTED, SUCCEEDED, LocalStatusStore
from etl.storage import sha256_hex

SEASON = 2025


@pytest.fixture
def status(tmp_path):
    return LocalStatusStore(tmp_path / "status.json")


def read_csv(storage, key):
    return list(csv.DictReader(io.StringIO(storage.get(key).decode())))


def test_success_publishes_all_outputs_with_schema(sample_lake, status):
    outcome = process_race(sample_lake, status, lake.manifest_key(SEASON, "abu_dhabi"))
    assert outcome.status == SUCCEEDED, outcome.errors
    for dataset, columns in CURATED_SCHEMAS.items():
        rows = read_csv(sample_lake, lake.curated_key(SEASON, dataset, "abu_dhabi"))
        assert rows, dataset
        assert tuple(rows[0].keys()) == columns
    results = read_csv(sample_lake, lake.curated_key(SEASON, "race_results", "abu_dhabi"))
    assert len(results) == 20
    assert results[0]["driver"] == "VER" and results[0]["points"] == "25.0"  # 2025 Abu Dhabi winner
    item = status.get("2025/abu_dhabi")
    assert item["status"] == SUCCEEDED and item["rows_in"] > 1000
    marker = json.loads(sample_lake.get(lake.success_marker_key(SEASON, "abu_dhabi")))
    assert marker["input_fingerprint"] == item["input_fingerprint"]


def test_duplicate_event_is_skipped_without_rewriting(sample_lake, status):
    key = lake.manifest_key(SEASON, "monaco")
    first = process_race(sample_lake, status, key)
    before = {k: sample_lake.sha256_of(k) for k in first.outputs}
    second = process_race(sample_lake, status, key)
    assert (second.status, second.reason) == ("SKIPPED", "duplicate")
    assert {k: sample_lake.sha256_of(k) for k in first.outputs} == before
    assert status.get("2025/monaco")["attempts"] == 1


def test_changed_input_is_reprocessed(sample_lake, status, tmp_path):
    key = lake.manifest_key(SEASON, "monaco")
    process_race(sample_lake, status, key)
    # Correct the weather file and publish a new manifest (as ingest would).
    weather_key = lake.raw_key(SEASON, "monaco", "weather.csv")
    new_weather = sample_lake.get(weather_key).replace(b",False,", b",True,", 1)
    sample_lake.put(weather_key, new_weather)
    manifest = lake.Manifest.from_json(sample_lake.get(key))
    manifest.files["weather.csv"]["sha256"] = sha256_hex(new_weather)
    sample_lake.put(key, manifest.to_json())

    outcome = process_race(sample_lake, status, key)
    assert (outcome.status, outcome.reason) == (SUCCEEDED, "input_changed")
    conditions = read_csv(sample_lake, lake.curated_key(SEASON, "race_conditions", "monaco"))
    assert conditions[0]["rainfall_observed"] == "true"


def test_malformed_input_rejected_and_nothing_published(sample_lake, status):
    key = lake.manifest_key(SEASON, "australian")
    laps_key = lake.raw_key(SEASON, "australian", "laps.csv")
    broken = sample_lake.get(laps_key).replace(b"LapTime,", b"Lap_Time,", 1)  # schema drift
    sample_lake.put(laps_key, broken)
    manifest = lake.Manifest.from_json(sample_lake.get(key))
    manifest.files["laps.csv"]["sha256"] = sha256_hex(broken)
    sample_lake.put(key, manifest.to_json())

    outcome = process_race(sample_lake, status, key)
    assert outcome.status == REJECTED
    assert any("missing required columns" in error for error in outcome.errors)
    assert sample_lake.list_keys(f"curated/{SEASON}/") == []
    assert sample_lake.list_keys(f"processed/{SEASON}/_rejections/australian/")
    assert status.get("2025/australian")["status"] == REJECTED
    # Same bad input again is not retried pointlessly.
    assert process_race(sample_lake, status, key).reason == "already_rejected"


def test_checksum_mismatch_rejected(sample_lake, status):
    laps_key = lake.raw_key(SEASON, "abu_dhabi", "laps.csv")
    sample_lake.put(laps_key, sample_lake.get(laps_key) + b"\n")  # changed after manifest
    outcome = process_race(sample_lake, status, lake.manifest_key(SEASON, "abu_dhabi"))
    assert outcome.status == REJECTED
    assert any("checksum mismatch" in error for error in outcome.errors)


def test_invalid_manifest_rejected(sample_lake, status):
    key = lake.manifest_key(SEASON, "zz_bad")
    sample_lake.put(key, b'{"season": 2025}')
    outcome = process_race(sample_lake, status, key)
    assert (outcome.status, outcome.reason) == (REJECTED, "invalid_manifest")


def test_transient_failure_records_failed_then_retry_succeeds(sample_lake, status, monkeypatch):
    key = lake.manifest_key(SEASON, "abu_dhabi")
    original_put = sample_lake.put
    calls = {"n": 0}

    def flaky_put(k, data, content_type="text/csv"):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TransientError("simulated S3 outage")
        return original_put(k, data, content_type)

    monkeypatch.setattr(sample_lake, "put", flaky_put)
    with pytest.raises(TransientError):
        process_race(sample_lake, status, key, run_id="attempt-1")
    assert status.get("2025/abu_dhabi")["status"] == FAILED

    outcome = process_race(sample_lake, status, key, run_id="attempt-2")
    assert (outcome.status, outcome.reason) == (SUCCEEDED, "retry_after_failure")
    assert status.get("2025/abu_dhabi")["attempts"] == 2


def test_superseded_run_does_not_publish(sample_lake, status, monkeypatch):
    key = lake.manifest_key(SEASON, "abu_dhabi")
    real_assert = status.assert_owner

    def steal_then_check(dataset_id, run_id):
        # A newer input claims the dataset while this run is transforming.
        status.claim(dataset_id, "newer-fingerprint", "newer-run", 120)
        return real_assert(dataset_id, run_id)

    monkeypatch.setattr(status, "assert_owner", steal_then_check)
    outcome = process_race(sample_lake, status, key)
    assert (outcome.status, outcome.reason) == ("SKIPPED", "superseded")
    assert sample_lake.list_keys(f"curated/{SEASON}/") == []
