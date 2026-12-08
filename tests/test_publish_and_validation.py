"""Static publisher, season validation and cross-season schema compatibility."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from app.analytics import DATASETS
from app.apex_api.data import LakeQueries, load_calendar
from app.publish import StaticPublisher, validate_and_publish
from app.season_validation import validate_season
from etl import lake
from etl.ingest import publish_raw
from etl.pipeline import process_race
from etl.schemas import CURATED_SCHEMAS
from etl.status import LocalStatusStore
from etl.storage import LocalStorage

from conftest import SAMPLE_DATA

CAL_2025 = SAMPLE_DATA / "2025" / "races.csv"


@pytest.fixture
def lake_2025(sample_lake):
    status = LocalStatusStore(sample_lake.root / "_status" / "runs.json")
    for race_id in ("australian", "monaco", "abu_dhabi"):
        assert process_race(sample_lake, status, lake.manifest_key(2025, race_id)).status == "SUCCEEDED"
    return sample_lake, status


@pytest.fixture
def lake_2024(tmp_path):
    storage = LocalStorage(tmp_path / "lake24")
    status = LocalStatusStore(tmp_path / "lake24" / "_status" / "runs.json")
    folder = SAMPLE_DATA / "2024" / "chinese"
    files = {name: (folder / name).read_bytes() for name in ("laps.csv", "results.csv", "weather.csv")}
    result = publish_raw(storage, 2024, "chinese", 5, "2024-04-21", files, {"tool": "test"}, 20 * 1024 * 1024)
    assert result.status == "uploaded", result.errors
    outcome = process_race(storage, status, lake.manifest_key(2024, "chinese"))
    storage.put(lake.calendar_key(2024), (SAMPLE_DATA / "2024" / "races.csv").read_bytes())
    return storage, outcome


def queries(root: Path, season: int):
    q = LakeQueries(root, season)
    q.rebuild()
    return lambda sql, params=None: q.query(sql, params)


# ------------------------------------------------------------------ cross-season compatibility
def test_real_2024_race_passes_the_unchanged_contracts_and_etl(lake_2024):
    storage, outcome = lake_2024
    assert outcome.status == "SUCCEEDED", outcome.errors
    assert outcome.stats["rows_race_results"] == 20 and outcome.stats["laps_in"] == 1032


def test_curated_schemas_are_identical_across_seasons(lake_2024, lake_2025):
    for dataset, columns in CURATED_SCHEMAS.items():
        headers = []
        for storage, season, race in ((lake_2024[0], 2024, "chinese"), (lake_2025[0], 2025, "monaco")):
            first = storage.get(lake.curated_key(season, dataset, race)).decode().splitlines()[0]
            headers.append(tuple(next(csv.reader([first]))))
        assert headers[0] == headers[1] == columns, dataset


# ------------------------------------------------------------------ season validation
def test_2025_sample_validation_flags_coverage_without_failures(lake_2025):
    storage, _ = lake_2025
    report = validate_season(queries(storage.root, 2025), 2025, load_calendar(CAL_2025))
    checks = {c["name"]: c for c in report["checks"]}
    assert report["failures"] == 0, [c for c in report["checks"] if c["status"] == "fail"]
    assert checks["race coverage"]["status"] == "warn" and checks["race coverage"]["data"]["processed"] == 3
    # The 2025 calendar records no event formats: sprint points are never claimed.
    assert checks["sprint results"]["status"] == "warn" and "Grand Prix points only" in checks["sprint results"]["detail"]
    assert checks["championship points per race"]["status"] == "pass"
    assert checks["curated schemas"]["status"] == "pass"


def test_validation_detects_cross_race_problems(lake_2025):
    storage, _ = lake_2025
    path = storage.root / "curated" / "2025" / "race_results" / "race_id=monaco" / "data.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    lines.append(lines[1])                                    # duplicate a driver row
    lines.append(lines[2].replace(",monaco,", ",atlantis,"))  # a race id outside the calendar
    path.write_bytes(("\n".join(lines) + "\n").encode())  # LF, exactly as the ETL writes
    report = validate_season(queries(storage.root, 2025), 2025, load_calendar(CAL_2025))
    failed = {c["name"] for c in report["checks"] if c["status"] == "fail"}
    assert {"duplicate keys", "season and race keys"} <= failed and report["ok"] is False


def test_season_without_sprint_results_reports_grand_prix_points_only(lake_2025, tmp_path):
    storage, status = lake_2025
    site = LocalStorage(tmp_path / "site")
    validate_and_publish(storage.root, 2025, storage, site, list(json.loads(
        (storage.root / "_status" / "runs.json").read_text()).values()), "2.0.0", fallback_calendar=CAL_2025)
    standings = json.loads(site.get("data/v1/2025/standings.json"))["data"]
    assert standings["points_basis"].startswith("Grand Prix points only")
    assert "drivers_with_sprints" not in standings


# ------------------------------------------------------------------ publisher
def test_publisher_writes_bounded_files_with_hosted_meta(lake_2025, tmp_path):
    storage, _ = lake_2025
    site = LocalStorage(tmp_path / "site")
    publisher = StaticPublisher(site)
    report = publisher.publish_season(storage.root, 2025, load_calendar(CAL_2025), [], None, storage)
    keys = set(site.list_keys("data/v1/2025/"))
    assert report.races == 3 and report.files == len(keys)
    for race in ("australian", "monaco", "abu_dhabi"):
        for kind in ("results", "pace", "stints", "pit-stops", "weather"):
            assert f"data/v1/2025/races/{race}/{kind}.json" in keys
    summary = json.loads(site.get("data/v1/2025/summary.json"))
    assert summary["meta"]["mode"] == "hosted" and summary["meta"]["verified"] is True
    assert summary["data"]["races_processed"] == 3 and summary["data"]["races_in_calendar"] == 24
    laps = json.loads(site.get("data/v1/2025/races/monaco/laps/LEC.json"))
    assert laps["data"] and all(row["driver"] == "LEC" for row in laps["data"])
    assert max(len(site.get(k)) for k in keys) < 1_500_000  # every file is bounded (largest: one race's laps)
    # Content-addressed: republishing unchanged data writes nothing new except timestamps.
    again = StaticPublisher(site, clock=publisher.clock).publish_season(
        storage.root, 2025, load_calendar(CAL_2025), [], None, storage)
    assert again.files == report.files


def test_published_files_match_the_local_api(lake_2025, tmp_path):
    """The hosted site and the local API serve identical analytics."""
    from fastapi.testclient import TestClient

    from app.apex_api.main import create_app
    from tests.test_apex_api import make_settings

    storage, _ = lake_2025
    site = LocalStorage(tmp_path / "site")
    StaticPublisher(site).publish_season(storage.root, 2025, load_calendar(CAL_2025), [], None, storage)
    api = TestClient(create_app(make_settings(tmp_path, "demo", storage.root)))
    for path, file in (("/api/season/2025/standings", "standings.json"), ("/api/races", "races.json"),
                       ("/api/races/monaco/pit-stops", "races/monaco/pit-stops.json"),
                       ("/api/season/2025/progression?top=5", "progression.json")):
        local = api.get(path).json()["data"]
        hosted = json.loads(site.get(f"data/v1/2025/{file}"))["data"]
        assert json.loads(json.dumps(local, default=str)) == hosted, path


def test_every_dataset_view_exists_for_validation(lake_2025):
    q = queries(lake_2025[0].root, 2025)
    for dataset in DATASETS:
        assert q(f"SELECT COUNT(*) AS n FROM {dataset}")[0]["n"] >= 0


@pytest.mark.parametrize("key", ["../x", "a/../../x", "/etc/passwd", "C:/x", "a//b", "", "a/./b", r"..\x"])
def test_local_storage_rejects_keys_outside_its_root(tmp_path, key):
    with pytest.raises(ValueError):
        LocalStorage(tmp_path).put(key, b"x")
