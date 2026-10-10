"""Lambda handler + S3 backend + DynamoDB status against moto (no real AWS)."""

from __future__ import annotations

import importlib
import json

import boto3
import pytest
from moto import mock_aws

from etl import lake
from etl.ingest import ingest_race, load_calendar
from etl.storage import S3Storage

from conftest import SAMPLE_DATA

BUCKET = "test-datalake"
TABLE = "test-runs"


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE, BillingMode="PROVISIONED",
            AttributeDefinitions=[{"AttributeName": "dataset_id", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "dataset_id", "KeyType": "HASH"}],
            ProvisionedThroughput={"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
        )
        monkeypatch.setenv("DATA_BUCKET", BUCKET)
        monkeypatch.setenv("STATUS_TABLE", TABLE)
        from etl import aws as aws_module
        aws_module.client.cache_clear()
        handler_module = importlib.import_module("app.lambda_handler")
        storage = S3Storage(BUCKET, s3)
        calendar = load_calendar(SAMPLE_DATA / "2025" / "races.csv")
        ingest_race(storage, SAMPLE_DATA / "2025", 2025, calendar["abu_dhabi"], 20 * 1024 * 1024)
        yield s3, ddb, handler_module
        aws_module.client.cache_clear()


def s3_event(key: str, bucket: str = BUCKET) -> dict:
    return {"Records": [{"eventSource": "aws:s3", "s3": {"bucket": {"name": bucket}, "object": {"key": key}}}]}


class Ctx:
    aws_request_id = "req-1"


def test_s3_backend_writes_checksum_metadata_and_skips_identical(aws):
    s3, _, _ = aws
    head = s3.head_object(Bucket=BUCKET, Key="raw/2025/abu_dhabi/laps.csv")
    assert len(head["Metadata"]["sha256"]) == 64
    storage = S3Storage(BUCKET, s3)
    assert storage.put("processed/x.csv", b"a,b\n") is True
    assert storage.put("processed/x.csv", b"a,b\n") is False


def test_handler_processes_manifest_event_end_to_end(aws):
    s3, ddb, handler = aws
    result = handler.handler(s3_event("raw/2025/abu_dhabi/_manifest.json"), Ctx())
    assert result["failed"] == [] and result["processed"][0]["status"] == "SUCCEEDED"
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix="curated/2025/")["Contents"]]
    assert "curated/2025/driver_race_pace/race_id=abu_dhabi/data.csv" in keys
    item = ddb.get_item(TableName=TABLE, Key={"dataset_id": {"S": "2025/abu_dhabi"}})["Item"]
    assert item["status"]["S"] == "SUCCEEDED"


def test_handler_duplicate_event_is_noop(aws):
    _, _, handler = aws
    handler.handler(s3_event("raw/2025/abu_dhabi/_manifest.json"), Ctx())
    again = handler.handler(s3_event("raw/2025/abu_dhabi/_manifest.json"), type("C", (), {"aws_request_id": "req-2"})())
    assert again["processed"][0]["status"] == "SKIPPED" and again["processed"][0]["reason"] == "duplicate"


@pytest.mark.parametrize("key", [
    "curated/2025/race_results/race_id=abu_dhabi/data.csv",   # our own output: recursion guard
    "processed/2025/abu_dhabi/_SUCCESS.json",
    "raw/2025/abu_dhabi/laps.csv",                            # data file, not the commit marker
])
def test_handler_ignores_non_manifest_keys(aws, key):
    _, _, handler = aws
    assert handler.handler(s3_event(key), Ctx()) == {"processed": [], "failed": []}


def test_handler_ignores_other_buckets(aws):
    _, _, handler = aws
    assert handler.handler(s3_event("raw/2025/abu_dhabi/_manifest.json", "someone-else"), Ctx())["processed"] == []


def test_handler_decodes_url_encoded_keys(aws):
    s3, _, handler = aws
    # S3 encodes keys in events; the race id itself is ASCII by design, but the
    # handler must still decode (e.g. '%5F' for '_').
    encoded = "raw/2025/abu%5Fdhabi/_manifest.json"
    result = handler.handler(s3_event(encoded), Ctx())
    assert result["processed"][0]["dataset_id"] == "2025/abu_dhabi"


def test_handler_replay_payload(aws):
    _, _, handler = aws
    result = handler.handler({"manifest_keys": ["raw/2025/abu_dhabi/_manifest.json"]}, Ctx())
    assert result["processed"][0]["status"] == "SUCCEEDED"


def test_handler_raises_on_failure_so_lambda_retries(aws, monkeypatch):
    _, _, handler = aws
    from etl.retry import TransientError

    def boom(*args, **kwargs):
        raise TransientError("simulated outage")

    monkeypatch.setattr(handler, "process_race", boom)
    with pytest.raises(RuntimeError, match="1 dataset"):
        handler.handler(s3_event("raw/2025/abu_dhabi/_manifest.json"), Ctx())


def test_manifest_key_parser_is_strict():
    assert lake.parse_manifest_key("raw/2025/monaco/_manifest.json") == (2025, "monaco")
    assert lake.parse_manifest_key("raw/2025/monaco/laps.csv") is None
    assert lake.parse_manifest_key("curated/2025/monaco/_manifest.json") is None
    assert lake.parse_manifest_key("raw/2025/Monaco GP/_manifest.json") is None
    assert lake.slugify_race("são_paulo") == "sao_paulo"
    assert json.loads(lake.Manifest(2025, "x", 1, "2025-01-01", {}, {}).to_json())["race_id"] == "x"
