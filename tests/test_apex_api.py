"""APEX API tests: demo mode on real sample data, cloud mode against moto, errors, telemetry."""

from __future__ import annotations

import json
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError, NoCredentialsError
from fastapi.testclient import TestClient
from moto import mock_aws

from app.apex_api.errors import from_aws, mask
from app.apex_api.main import create_app
from app.apex_api.settings import ROOT, Settings
from etl import lake
from etl.pipeline import process_race
from etl.status import LocalStatusStore

from conftest import SAMPLE_DATA

SEASON = 2025
BUCKET_TEMPLATE = "apex-test-{account_id}-{region}"


def make_settings(tmp_path: Path, mode: str, demo_lake: Path, telemetry: Path | None = None) -> Settings:
    return Settings(
        mode=mode, season=SEASON, region="us-east-1", bucket_template=BUCKET_TEMPLATE,
        status_table="apex-runs", etl_function="apex-etl", dlq="apex-dlq", alerts_topic="apex-alerts",
        alarm_prefix="apex", cache_dir=tmp_path / "cache", demo_lake=demo_lake,
        telemetry_source=telemetry or tmp_path / "no_telemetry", calendar_csv=SAMPLE_DATA / "2025" / "races.csv",
    )


@pytest.fixture
def built_lake(sample_lake, tmp_path):
    """Sample races ingested AND processed with the current ETL code (the demo lake)."""
    status = LocalStatusStore(sample_lake.root / "_status" / "pipeline_runs.json")
    for race_id in ("australian", "monaco", "abu_dhabi"):
        assert process_race(sample_lake, status, lake.manifest_key(SEASON, race_id)).status == "SUCCEEDED"
    return sample_lake.root


def synthetic_telemetry(root: Path) -> Path:
    """laps.csv + telemetry/VER.csv for monaco: 2 laps x 400 samples, known values."""
    race = root / str(SEASON) / "monaco"
    (race / "telemetry").mkdir(parents=True)
    laps = ["Driver,LapNumber,LapStartTime,Time,LapTime,Compound,TyreLife",
            "VER,1.0,0 days 01:00:00,0 days 01:01:20,0 days 00:01:20,MEDIUM,1.0",
            "VER,2.0,0 days 01:01:20,0 days 01:02:40,0 days 00:01:20,MEDIUM,2.0"]
    (race / "laps.csv").write_text("\n".join(laps) + "\n", encoding="utf-8")
    rows = ["SessionTime,Distance,Speed,Throttle,Brake,nGear,RPM,DRS"]
    for i in range(800):  # 0.2 s apart -> 160 s = 2 laps
        seconds = 3600 + i * 0.2
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        rows.append(f"0 days {int(h):02d}:{int(m):02d}:{s:06.3f},{i * 10.0},{100 + i % 200},{(i * 7) % 101},"
                    f"{'True' if i % 50 < 5 else 'False'},{1 + i % 8},{9000 + i},{12 if i % 100 < 10 else 1}")
    (race / "telemetry" / "VER.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return root


@pytest.fixture
def demo_client(built_lake, tmp_path):
    telemetry = synthetic_telemetry(tmp_path / "telemetry_src")
    return TestClient(create_app(make_settings(tmp_path, "demo", built_lake, telemetry)))


# ----------------------------------------------------------------- demo mode
def test_demo_data_is_labelled_unverified(demo_client):
    body = demo_client.get("/api/season/2025/summary").json()
    assert body["meta"]["source"] == "local-demo" and body["meta"]["verified"] is False
    assert "DEMO" in body["meta"]["warning"]
    assert body["data"]["races_processed"] == 3 and body["data"]["races_in_calendar"] == 24


def test_standings_and_races(demo_client):
    standings = demo_client.get("/api/season/2025/standings").json()["data"]
    assert standings["drivers"][0]["standing"] == 1
    races = demo_client.get("/api/races").json()["data"]
    assert len(races) == 24 and sum(r["processed"] for r in races) == 3
    australia = next(r for r in races if r["race_id"] == "australian")
    assert australia["winner"] == "NOR" and australia["rainfall"] is True


def test_race_endpoints_and_pagination(demo_client):
    for kind in ("results", "pace", "stints", "pit-stops", "weather"):
        response = demo_client.get(f"/api/races/monaco/{kind}")
        assert response.status_code == 200 and response.json()["data"], kind
    page = demo_client.get("/api/races/monaco/laps?driver=LEC&limit=10&offset=5").json()
    assert len(page["data"]) == 10 and page["meta"]["offset"] == 5 and page["meta"]["total"] > 50


def test_not_found_and_validation_errors(demo_client):
    assert demo_client.get("/api/races/atlantis/results").json()["code"] == "race_not_found"
    assert demo_client.get("/api/races/miami/results").json()["code"] == "race_not_processed"
    assert demo_client.get("/api/season/2024/summary").status_code == 404
    assert demo_client.get("/api/races/monaco/laps?driver=lec").status_code == 422
    assert demo_client.get("/api/datasets/race_results;DROP/preview").status_code == 404


def test_pipeline_status_in_demo_and_operations_refused(demo_client):
    status = demo_client.get("/api/pipeline/status").json()
    assert status["meta"]["source"] == "local-demo"
    assert status["data"]["summary"]["counts"] == {"SUCCEEDED": 3}
    ops = demo_client.get("/api/pipeline/operations")
    assert ops.status_code == 503 and ops.json()["code"] == "aws_not_used_in_demo"


def test_dataset_catalog_and_preview(demo_client):
    catalog = {d["name"]: d for d in demo_client.get("/api/datasets").json()["data"]}
    assert set(catalog) >= {"race_results", "pit_stops", "laps", "driving_style"}
    assert catalog["race_results"]["rows"] == 60 and catalog["race_results"]["objects"] == 3
    assert catalog["driving_style"]["rows"] == 0  # not built in the demo lake: reported, not invented
    preview = demo_client.get("/api/datasets/pit_stops/preview?race_id=monaco&limit=5").json()
    assert len(preview["data"]["rows"]) == 5 and preview["meta"]["total"] > 5
    assert [c["name"] for c in preview["data"]["columns"]][:3] == ["season", "round", "race_id"]


def test_telemetry_trace_slices_one_lap_and_caches(demo_client):
    first = demo_client.get("/api/telemetry/monaco/VER/laps/2?max_points=100").json()
    data = first["data"]
    assert first["meta"]["source"] == "local-telemetry" and first["meta"]["verified"] is True
    assert data["samples_total"] == 400 and data["samples_returned"] == 100
    assert data["trace"]["distance_m"][0] == 0.0 and data["lap_time_s"] == 80.0 and data["tyre_life"] == 2
    assert set(data["trace"]["brake"]) <= {0, 1} and data["cached"] is False
    assert demo_client.get("/api/telemetry/monaco/VER/laps/2?max_points=100").json()["data"]["cached"] is True
    assert demo_client.get("/api/telemetry/monaco/VER/laps/7").json()["code"] == "lap_not_found"
    assert demo_client.get("/api/telemetry/monaco/HAM/laps/1").json()["code"] == "telemetry_driver_missing"
    assert demo_client.get("/api/telemetry/abu_dhabi/drivers").json()["code"] == "telemetry_unavailable"
    assert demo_client.get("/api/telemetry/monaco/../laps/1").status_code in {400, 404}


# ----------------------------------------------------------------- cloud mode (moto)
@pytest.fixture
def cloud(built_lake, tmp_path):
    with mock_aws():
        account = boto3.client("sts", region_name="us-east-1").get_caller_identity()["Account"]
        bucket = BUCKET_TEMPLATE.format(account_id=account, region="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=bucket)
        for path in built_lake.rglob("*"):
            key = path.relative_to(built_lake).as_posix()
            if path.is_file() and key.startswith(("curated/", "processed/", "raw/")):
                s3.put_object(Bucket=bucket, Key=key, Body=path.read_bytes())
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(TableName="apex-runs", BillingMode="PROVISIONED",
                         AttributeDefinitions=[{"AttributeName": "dataset_id", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "dataset_id", "KeyType": "HASH"}],
                         ProvisionedThroughput={"ReadCapacityUnits": 1, "WriteCapacityUnits": 1})
        ddb.put_item(TableName="apex-runs", Item={"dataset_id": {"S": "2025/monaco"}, "status": {"S": "SUCCEEDED"},
                                                 "rows_in": {"N": "1605"}, "duration_ms": {"N": "1100"},
                                                 "updated_at": {"S": "2026-10-10T20:00:00Z"}})
        ddb.put_item(TableName="apex-runs", Item={"dataset_id": {"S": "2025/zz_bad"}, "status": {"S": "REJECTED"},
                                                 "errors": {"L": [{"S": "laps.csv: missing required columns"}]},
                                                 "updated_at": {"S": "2026-10-10T21:00:00Z"}})
        from etl import aws as aws_module
        aws_module.client.cache_clear()
        settings = make_settings(tmp_path, "cloud", built_lake)
        client = TestClient(create_app(settings))
        yield client, s3, bucket, settings
        aws_module.client.cache_clear()


def test_cloud_mode_reads_s3_and_labels_verified(cloud):
    client, _, _, settings = cloud
    body = client.get("/api/season/2025/summary").json()
    assert body["meta"]["source"] == "aws-s3" and body["meta"]["verified"] is True and body["meta"]["synced_at"]
    assert body["data"]["races_processed"] == 3
    # Only allow-listed prefixes are mirrored: never raw inputs.
    assert not (settings.cache_dir / "raw").exists()
    assert (settings.cache_dir / "curated" / "2025" / "race_results").is_dir()


def test_cloud_mirror_is_incremental_and_faithful(cloud):
    client, s3, bucket, settings = cloud
    client.get("/api/races")
    report = client.post("/api/refresh").json()["data"]
    assert report["downloaded"] == 0 and report["listed"] > 0
    s3.delete_object(Bucket=bucket, Key="curated/2025/race_conditions/race_id=monaco/data.csv")
    report = client.post("/api/refresh").json()["data"]
    assert report["removed"] == 1
    assert not (settings.cache_dir / "curated/2025/race_conditions/race_id=monaco/data.csv").exists()
    assert client.get("/api/races/monaco/weather").json()["code"] == "race_not_processed"


def test_cloud_pipeline_status_from_dynamodb(cloud):
    client, *_ = cloud
    body = client.get("/api/pipeline/status").json()
    assert body["meta"]["source"] == "aws-dynamodb"
    assert body["data"]["summary"]["counts"] == {"SUCCEEDED": 1, "REJECTED": 1}
    rejected = client.get("/api/pipeline/status?status=REJECTED").json()["data"]["runs"]
    assert rejected[0]["errors"] == ["laps.csv: missing required columns"]


def test_failed_refresh_serves_stale_cache_with_warning(cloud, monkeypatch):
    client, *_ = cloud
    client.get("/api/races")  # populate cache
    state = client.app.state.apex

    def broken(force=False):
        raise from_aws(ClientError({"Error": {"Code": "AccessDenied"}}, "ListObjectsV2"), "S3 sync")

    monkeypatch.setattr(state.mirror, "refresh", broken)
    body = client.get("/api/races").json()
    assert body["meta"]["stale"] is True and "aws_access_denied" in body["meta"]["warning"]


def test_failed_refresh_without_cache_is_an_error(cloud, monkeypatch, tmp_path):
    client, *_ = cloud
    state = client.app.state.apex
    monkeypatch.setattr(state.mirror, "index", lambda: {"objects": {}})
    monkeypatch.setattr(state.mirror, "refresh",
                        lambda force=False: (_ for _ in ()).throw(from_aws(NoCredentialsError(), "S3 sync")))
    response = client.get("/api/season/2025/summary")
    assert response.status_code == 503 and response.json()["code"] == "aws_credentials_unavailable"


def test_cloud_without_credentials_reports_honestly(built_lake, tmp_path, monkeypatch):
    from etl import aws as aws_module

    def no_creds(*args, **kwargs):
        raise NoCredentialsError()

    aws_module.client.cache_clear()
    monkeypatch.setattr(aws_module.boto3, "client",
                        lambda *a, **k: type("C", (), {"get_caller_identity": staticmethod(no_creds)})())
    client = TestClient(create_app(make_settings(tmp_path, "cloud", built_lake)))
    aws_module.client.cache_clear()
    health = client.get("/api/health").json()
    assert health["aws"]["authenticated"] is False and health["aws"]["error"]["code"] == "aws_credentials_unavailable"
    assert client.get("/api/races").status_code == 503


# ----------------------------------------------------------------- errors & secrets
@pytest.mark.parametrize("code, status, api_code", [
    ("AccessDenied", 403, "aws_access_denied"),
    ("ExpiredToken", 401, "aws_credentials_invalid"),
    ("NoSuchKey", 404, "aws_resource_missing"),
    ("ThrottlingException", 503, "aws_throttled"),
    ("InternalError", 502, "aws_error"),
])
def test_aws_error_mapping(code, status, api_code):
    error = from_aws(ClientError({"Error": {"Code": code, "Message": "secret detail 123456789012"}}, "Op"), "x")
    assert (error.status, error.code) == (status, api_code)
    assert "secret detail" not in error.message


def test_account_ids_are_masked():
    assert mask("arn:aws:sqs:us-east-1:123456789012:q") == "arn:aws:sqs:us-east-1:1234****9012:q"


def test_health_never_exposes_secrets(demo_client):
    text = json.dumps(demo_client.get("/api/health").json())
    for needle in ("AKIA", "aws_secret", "SecretAccessKey", "SessionToken"):
        assert needle not in text


def test_openapi_documents_all_routes(demo_client):
    paths = demo_client.get("/api/openapi.json").json()["paths"]
    for route in ("/api/health", "/api/season/{season_id}/summary", "/api/races", "/api/races/{race_id}/pit-stops",
                  "/api/telemetry/{race_id}/{driver}/laps/{lap}", "/api/pipeline/status", "/api/datasets"):
        assert route in paths


def test_local_api_lists_its_single_protected_season(demo_client):
    body = demo_client.get("/api/seasons").json()
    assert [s["season"] for s in body["data"]["seasons"]] == [2025]
    assert body["data"]["policy"]["jobs_enabled"] is False and body["data"]["seasons"][0]["protected"] is True


def test_season_query_parameter_is_accepted_by_race_routes(demo_client):
    # The frontend appends ?season= to every read; the local API serves its configured season.
    assert demo_client.get("/api/races?season=2025").status_code == 200
    assert demo_client.get("/api/races/monaco/results?season=2025").status_code == 200
    assert demo_client.get("/api/season/2024/summary").json()["code"] == "season_not_available"
