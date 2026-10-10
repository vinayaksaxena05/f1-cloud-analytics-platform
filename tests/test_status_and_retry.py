from __future__ import annotations

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from etl.retry import TransientError, is_transient, with_retry
from etl.status import (
    FAILED, IN_PROGRESS, REJECTED, SUCCEEDED, DynamoStatusStore, RunOwnershipLost, _decide,
)

NOW = 1_000_000.0


@pytest.mark.parametrize("item, fingerprint, run_id, expected", [
    (None, "fp", "r", (True, "new")),
    ({"status": SUCCEEDED, "input_fingerprint": "fp"}, "fp", "r", (False, "duplicate")),
    ({"status": SUCCEEDED, "input_fingerprint": "old"}, "fp", "r", (True, "input_changed")),
    ({"status": FAILED, "input_fingerprint": "fp"}, "fp", "r", (True, "retry_after_failure")),
    ({"status": REJECTED, "input_fingerprint": "fp"}, "fp", "r", (False, "already_rejected")),
    ({"status": IN_PROGRESS, "input_fingerprint": "fp", "run_id": "x", "lease_expires_at": NOW + 60},
     "fp", "r", (False, "in_progress")),
    ({"status": IN_PROGRESS, "input_fingerprint": "fp", "run_id": "x", "lease_expires_at": NOW - 1},
     "fp", "r", (True, "lease_expired")),
    ({"status": IN_PROGRESS, "input_fingerprint": "fp", "run_id": "r", "lease_expires_at": NOW + 60},
     "fp", "r", (True, "resumed_after_crash")),
])
def test_claim_decisions(item, fingerprint, run_id, expected):
    decision = _decide(item, fingerprint, NOW, run_id)
    assert (decision.claimed, decision.reason) == expected


@pytest.fixture
def dynamo_store():
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="runs", BillingMode="PROVISIONED",
            AttributeDefinitions=[{"AttributeName": "dataset_id", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "dataset_id", "KeyType": "HASH"}],
            ProvisionedThroughput={"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
        )
        clock = {"t": NOW}
        yield DynamoStatusStore("runs", ddb, clock=lambda: clock["t"]), clock


def test_dynamo_store_full_lifecycle(dynamo_store):
    store, clock = dynamo_store
    assert store.claim("2025/x", "fp1", "run-a", 120).reason == "new"
    assert store.claim("2025/x", "fp1", "run-b", 120).reason == "in_progress"
    store.complete("2025/x", "run-a", SUCCEEDED, {"rows_in": 10, "outputs": ["a", "b"], "stats": {"k": 1.5}})
    item = store.get("2025/x")
    assert item["status"] == SUCCEEDED and item["rows_in"] == 10 and item["outputs"] == ["a", "b"]
    assert item["stats"] == {"k": 1.5} and "lease_expires_at" not in item
    assert store.claim("2025/x", "fp1", "run-c", 120).reason == "duplicate"
    assert store.claim("2025/x", "fp2", "run-d", 120).reason == "input_changed"
    assert store.get("2025/x")["attempts"] == 2


def test_dynamo_store_lease_expiry_and_ownership(dynamo_store):
    store, clock = dynamo_store
    store.claim("2025/y", "fp", "crashed-run", 120)
    clock["t"] += 121
    assert store.claim("2025/y", "fp", "rescuer", 120).reason == "lease_expired"
    with pytest.raises(RunOwnershipLost):
        store.complete("2025/y", "crashed-run", SUCCEEDED, {})
    with pytest.raises(RunOwnershipLost):
        store.assert_owner("2025/y", "crashed-run")
    store.assert_owner("2025/y", "rescuer")


def _client_error(code: str, status: int = 400) -> ClientError:
    return ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "Op")


def test_transient_classification():
    assert is_transient(_client_error("ThrottlingException"))
    assert is_transient(_client_error("Whatever", 503))
    assert is_transient(TimeoutError())
    assert not is_transient(_client_error("AccessDenied", 403))
    assert not is_transient(ValueError("bad data"))


def test_retry_succeeds_after_transient_failures_with_bounded_backoff():
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise TransientError("blip")
        return "ok"

    assert with_retry(flaky, description="t", attempts=4, sleep=sleeps.append) == "ok"
    assert len(calls) == 3 and len(sleeps) == 2
    assert all(0 <= delay <= 5.0 for delay in sleeps)


def test_retry_gives_up_after_max_attempts():
    calls = []

    def always_fail():
        calls.append(1)
        raise TransientError("down")

    with pytest.raises(TransientError):
        with_retry(always_fail, description="t", attempts=3, sleep=lambda _: None)
    assert len(calls) == 3


def test_non_transient_error_is_not_retried():
    calls = []

    def denied():
        calls.append(1)
        raise _client_error("AccessDenied", 403)

    with pytest.raises(ClientError):
        with_retry(denied, description="t", attempts=5, sleep=lambda _: None)
    assert len(calls) == 1
