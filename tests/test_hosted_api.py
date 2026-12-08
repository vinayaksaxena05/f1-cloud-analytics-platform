"""Hosted API (Lambda function URL handler): auth, validation, job lifecycle, routing."""

from __future__ import annotations

import hashlib
import json

import boto3
import pytest
from moto import mock_aws

TOKEN = "test-operator-token-0123456789abcdef"
TABLE = "runs-hosted"


class Context:
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:f1cap-apex-api"


@pytest.fixture
def api(monkeypatch):
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(TableName=TABLE, BillingMode="PROVISIONED",
                         ProvisionedThroughput={"ReadCapacityUnits": 5, "WriteCapacityUnits": 5},
                         AttributeDefinitions=[{"AttributeName": "dataset_id", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "dataset_id", "KeyType": "HASH"}])
        ddb.put_item(TableName=TABLE, Item={"dataset_id": {"S": "2025/monaco"}, "status": {"S": "SUCCEEDED"},
                                            "updated_at": {"S": "2026-10-10T20:00:00.000000Z"},
                                            "duration_ms": {"N": "1100"}})
        sqs = boto3.client("sqs", region_name="us-east-1")
        queue_url = sqs.create_queue(QueueName="jobs")["QueueUrl"]
        env = {"STATUS_TABLE": TABLE, "ETL_FUNCTION": "etl", "ETL_DLQ": "etl-dlq", "ALERTS_TOPIC": "alerts",
               "WORKER_FUNCTION": "worker", "JOB_QUEUE": "jobs", "JOB_DLQ": "jobs-dlq", "JOB_QUEUE_URL": queue_url,
               "OPERATOR_TOKEN_SHA256": hashlib.sha256(TOKEN.encode()).hexdigest(), "MIN_SEASON": "2018",
               "MAX_SEASON": "2025", "PROTECTED_SEASONS": "2025", "PIPELINE_VERSION": "2.0.0",
               "MAX_JOBS_PER_DAY": "3", "AWS_REGION": "us-east-1"}
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        from app import hosted_api
        from etl.aws import client

        client.cache_clear()
        hosted_api._state.clear()

        def call(method: str, path: str, body=None, token: str | None = None, query: str = ""):
            headers = {"X-Apex-Operator-Token": token} if token is not None else {}
            event = {"rawPath": path, "rawQueryString": query, "headers": headers,
                     "requestContext": {"http": {"method": method}},
                     "body": body if isinstance(body, str) or body is None else json.dumps(body)}
            response = hosted_api.handler(event, Context())
            return response["statusCode"], json.loads(response["body"]), response["headers"]

        yield {"call": call, "sqs": sqs, "queue_url": queue_url, "ddb": ddb}
        hosted_api._state.clear()
        client.cache_clear()


def test_health_reports_hosted_mode_and_masks_the_account(api):
    status, body, headers = api["call"]("GET", "/api/health")
    assert status == 200 and body["mode"] == "hosted" and body["aws"]["account"] == "1234****9012"
    assert body["jobs"]["enabled"] is True and "max-age" in headers["cache-control"]


def test_seasons_list_the_allow_listed_range_with_protection(api):
    status, body, _ = api["call"]("GET", "/api/seasons")
    seasons = {s["season"]: s for s in body["data"]["seasons"]}
    assert status == 200 and sorted(seasons) == list(range(2018, 2026))
    assert seasons[2025]["protected"] is True and seasons[2024]["status"] == "NOT_PROCESSED"
    assert body["data"]["policy"]["max_jobs_per_day"] == 3 and body["data"]["active_job"] is None


@pytest.mark.parametrize("token, status, code", [
    (None, 401, "operator_token_required"), ("", 401, "operator_token_required"),
    ("wrong-token", 403, "operator_token_invalid"), ("x" * 500, 401, "operator_token_required"),
])
def test_job_submission_requires_the_operator_token(api, token, status, code):
    got, body, _ = api["call"]("POST", "/api/jobs", {"season": 2024}, token=token)
    assert (got, body["code"]) == (status, code)
    assert "Messages" not in api["sqs"].receive_message(QueueUrl=api["queue_url"])


def test_jobs_are_disabled_without_a_configured_token_hash(api, monkeypatch):
    monkeypatch.setenv("OPERATOR_TOKEN_SHA256", "")
    status, body, _ = api["call"]("POST", "/api/jobs", {"season": 2024}, token=TOKEN)
    assert status == 503 and body["code"] == "jobs_disabled"


@pytest.mark.parametrize("payload, code", [
    ({"season": "2024"}, "invalid_field"), ({"season": 2017}, "unsupported_season"),
    ({"season": 2024, "command": "rm -rf /"}, "unknown_fields"), ({}, "invalid_season"),
    ("not json", "invalid_json"), ("[2024]", "invalid_json"), ({"season": True}, "invalid_field"),
    ({"season": 2024, "reprocess": "yes"}, "invalid_field"),
])
def test_request_validation(api, payload, code):
    status, body, _ = api["call"]("POST", "/api/jobs", payload, token=TOKEN)
    assert status == 400 and body["code"] == code


def test_oversized_body_is_rejected(api):
    status, body, _ = api["call"]("POST", "/api/jobs", json.dumps({"season": 2024, "pad": "x" * 3000}), token=TOKEN)
    assert status == 413 and body["code"] == "body_too_large"


def test_submit_poll_and_duplicate(api):
    status, body, _ = api["call"]("POST", "/api/jobs", {"season": 2024}, token=TOKEN)
    assert status == 202 and body["data"]["status"] == "QUEUED" and body["data"]["races_expected"] is None
    job_id = body["data"]["job_id"]
    message = api["sqs"].receive_message(QueueUrl=api["queue_url"])["Messages"][0]
    assert json.loads(message["Body"]) == {"type": "plan", "job_id": job_id}

    status, polled, _ = api["call"]("GET", f"/api/jobs/{job_id}")
    assert status == 200 and polled["data"]["job_id"] == job_id and polled["data"]["race_states"] == {}

    status, dup, _ = api["call"]("POST", "/api/jobs", {"season": 2023}, token=TOKEN)
    assert status == 409 and dup["code"] == "job_active" and dup["details"]["active_job_id"] == job_id

    status, listed, _ = api["call"]("GET", "/api/jobs", query="season=2024&limit=5")
    assert status == 200 and [j["job_id"] for j in listed["data"]] == [job_id]
    _, seasons, _ = api["call"]("GET", "/api/seasons")
    assert seasons["data"]["active_job"]["job_id"] == job_id


def test_protected_season_and_retry_rules(api):
    status, body, _ = api["call"]("POST", "/api/jobs", {"season": 2025, "reprocess": True}, token=TOKEN)
    assert status == 409 and body["code"] == "season_protected"
    _, created, _ = api["call"]("POST", "/api/jobs", {"season": 2024}, token=TOKEN)
    job_id = created["data"]["job_id"]
    status, body, _ = api["call"]("POST", f"/api/jobs/{job_id}/retry", token=TOKEN)
    assert status == 409 and body["code"] == "job_not_retryable"
    status, body, _ = api["call"]("POST", f"/api/jobs/{job_id}/retry", token=None)
    assert status == 401


def test_pipeline_status_excludes_job_items(api):
    api["call"]("POST", "/api/jobs", {"season": 2024}, token=TOKEN)
    status, body, _ = api["call"]("GET", "/api/pipeline/status", query="limit=10")
    assert status == 200 and body["data"]["summary"]["datasets"] == 1
    assert [r["dataset_id"] for r in body["data"]["runs"]] == ["2025/monaco"]


@pytest.mark.parametrize("method, path, query", [
    ("GET", "/api/unknown", ""), ("DELETE", "/api/jobs", ""), ("GET", "/api/jobs/not-a-job-id-at-all-xx", ""),
    ("GET", "/api/../../etc/passwd", ""),
])
def test_unknown_routes_are_404(api, method, path, query):
    status, body, _ = api["call"](method, path, query=query)
    assert status == 404 and body["error"] == "request_failed"


@pytest.mark.parametrize("query", ["limit=0", "limit=9999", "limit=abc", "status=DROP", "offset=-1"])
def test_bounded_query_parameters(api, query):
    status, body, _ = api["call"]("GET", "/api/pipeline/status", query=query)
    assert status == 400 and body["code"] == "invalid_parameter"


def test_errors_never_leak_account_ids(api):
    status, body, _ = api["call"]("GET", "/api/jobs/2024-20260101000000-abcdef")
    assert status == 404 and "123456789012" not in json.dumps(body)


def test_worker_trigger_is_enabled_only_for_an_accepted_job(api, monkeypatch):
    from app import hosted_api

    calls = []
    monkeypatch.setattr(hosted_api, "_set_worker_trigger", lambda enabled: calls.append(enabled))
    api["call"]("POST", "/api/jobs", {"season": 2024}, token="wrong")
    api["call"]("POST", "/api/jobs", {"season": 2017}, token=TOKEN)
    assert calls == []  # refused requests never start compute
    status, _, _ = api["call"]("POST", "/api/jobs", {"season": 2024}, token=TOKEN)
    assert status == 202 and calls == [True]


# ------------------------------------------------------------------ interim static serving (EDGE_MODE=lambda-url)
@pytest.fixture
def site(api, monkeypatch):
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="site")
    s3.put_object(Bucket="site", Key="index.html", Body=b"<!doctype html><div id=root></div>" + b" " * 2000,
                  ContentType="text/html; charset=utf-8", CacheControl="no-cache")
    s3.put_object(Bucket="site", Key="assets/index-abc.js", Body=b"console.log(1)", ContentType="application/javascript",
                  CacheControl="public, max-age=31536000, immutable")
    s3.put_object(Bucket="site", Key="assets/font-x.woff2", Body=bytes(range(256)), ContentType="font/woff2")
    s3.put_object(Bucket="site", Key="data/v1/2025/summary.json", Body=b'{"data": {}}', ContentType="application/json")
    s3.put_object(Bucket="site", Key="releases/r1/index.html", Body=b"private")
    monkeypatch.setenv("EDGE_MODE", "lambda-url")
    monkeypatch.setenv("SITE_BUCKET", "site")
    return api


def _raw(api, path, method="GET", headers=None):
    from app import hosted_api
    event = {"rawPath": path, "rawQueryString": "", "headers": headers or {},
             "requestContext": {"http": {"method": method}}}
    return hosted_api.handler(event, Context())


def test_spa_routes_and_index_are_served_with_security_headers(site):
    import base64
    import gzip
    for path in ("/", "/overview", "/seasons", "/index.html"):
        r = _raw(site, path, headers={"accept-encoding": "gzip, br"})
        assert r["statusCode"] == 200, path
        assert gzip.decompress(base64.b64decode(r["body"])).startswith(b"<!doctype html>")
        assert r["headers"]["content-encoding"] == "gzip" and r["headers"]["cache-control"] == "no-cache"
        assert "frame-ancestors 'none'" in r["headers"]["content-security-policy"]
        assert r["headers"]["strict-transport-security"].startswith("max-age=31536000")


def test_assets_and_published_data_keep_their_cache_headers(site):
    import base64
    js = _raw(site, "/assets/index-abc.js")
    assert js["statusCode"] == 200 and "immutable" in js["headers"]["cache-control"]
    font = _raw(site, "/assets/font-x.woff2", headers={"accept-encoding": "gzip"})
    assert base64.b64decode(font["body"]) == bytes(range(256)) and "content-encoding" not in font["headers"]
    data = _raw(site, "/data/v1/2025/summary.json")
    assert data["statusCode"] == 200 and data["headers"]["content-type"] == "application/json"
    again = _raw(site, "/assets/index-abc.js", headers={"if-none-match": js["headers"]["etag"]})
    assert again["statusCode"] == 304


@pytest.mark.parametrize("path, code", [
    ("/releases/r1/index.html", 404), ("/data/v1/2023/summary.json", 404), ("/assets/../index.html", 404),
    ("/secret.txt", 404), ("/data/v1/2025/../../releases/r1/index.html", 404), ("/" + "a" * 300, 404),
])
def test_only_allow_listed_site_objects_are_reachable(site, path, code):
    r = _raw(site, path)
    assert r["statusCode"] == code and r["body"] and "private" not in r["body"]


def test_static_paths_are_read_only(site):
    assert _raw(site, "/index.html", method="POST")["statusCode"] == 405
    assert _raw(site, "/api/jobs", method="POST")["statusCode"] == 401  # API routing is unchanged


def test_static_serving_is_off_in_cloudfront_mode(site, monkeypatch):
    monkeypatch.setenv("EDGE_MODE", "cloudfront")
    assert _raw(site, "/index.html")["statusCode"] == 404
