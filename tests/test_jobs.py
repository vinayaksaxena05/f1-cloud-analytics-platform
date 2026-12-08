"""Job registry: season validation, duplicate/concurrent submissions, state transitions, recovery."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from etl.jobs import (
    FAILED, PARTIAL, RACE_FAILED, RACE_SKIPPED, RACE_SUCCEEDED, RUNNING, SUCCEEDED,
    JobError, JobInactive, JobStore, SeasonPolicy, is_race_run_key, public_job, scan_race_runs,
)

TABLE = "jobs-test"
POLICY = SeasonPolicy(min_season=2018, max_season=2025, protected=frozenset({2025}), pipeline_version="2.0.0",
                      max_jobs_per_day=3, max_job_runtime_s=5400, heartbeat_stale_s=900)
RACES = [{"race_id": "bahrain", "round": 1, "name": "Bahrain Grand Prix", "event_format": "conventional"},
         {"race_id": "chinese", "round": 5, "name": "Chinese Grand Prix", "event_format": "sprint_qualifying"}]


class Clock:
    def __init__(self, now: float = 1_790_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def ddb():
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(TableName=TABLE, BillingMode="PROVISIONED",
                            ProvisionedThroughput={"ReadCapacityUnits": 2, "WriteCapacityUnits": 2},
                            AttributeDefinitions=[{"AttributeName": "dataset_id", "AttributeType": "S"}],
                            KeySchema=[{"AttributeName": "dataset_id", "KeyType": "HASH"}])
        yield client


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(ddb, clock):
    return JobStore(TABLE, ddb, POLICY, clock=clock)


# ------------------------------------------------------------------ season validation
@pytest.mark.parametrize("value, code", [
    ("2024", "invalid_season"), (True, "invalid_season"), (2024.0, "invalid_season"), (None, "invalid_season"),
    (2017, "unsupported_season"), (2026, "unsupported_season"), (-1, "unsupported_season"),
    ("2024; rm -rf /", "invalid_season"), ("../2025", "invalid_season"),
])
def test_only_allow_listed_integer_seasons_are_accepted(value, code):
    with pytest.raises(JobError) as error:
        POLICY.validate(value)
    assert error.value.code == code and error.value.status == 400


def test_supported_seasons_are_newest_first():
    assert POLICY.supported()[0] == 2025 and POLICY.supported()[-1] == 2018


def test_protected_season_cannot_be_requested(store):
    with pytest.raises(JobError) as error:
        store.create_job(2025, reprocess=True)
    assert error.value.code == "season_protected"
    assert store.get_lock() is None


# ------------------------------------------------------------------ creation and duplicates
def test_create_job_records_registry_and_lock(store):
    job = store.create_job(2024)
    assert job["status"] == "QUEUED" and job["season"] == 2024 and job["races_expected"] is None
    assert job["dataset_locations"] == {"raw": "raw/2024/", "processed": "processed/2024/",
                                        "curated": "curated/2024/", "published": "data/v1/2024/"}
    assert store.get_lock()["job_id"] == job["job_id"]
    season = store.get_season(2024)
    assert season["status"] == "QUEUED" and season["active_job_id"] == job["job_id"] and season["retry_count"] == 1


def test_duplicate_submission_for_any_season_is_refused_while_a_job_is_active(store):
    first = store.create_job(2024)
    for season in (2024, 2023):
        with pytest.raises(JobError) as error:
            store.create_job(season)
        assert error.value.status == 409 and error.value.code == "job_active"
        assert error.value.details["active_job_id"] == first["job_id"]


def test_concurrent_submissions_admit_exactly_one(ddb, clock):
    # Two API instances racing: both read "no lock", only one conditional write wins.
    a, b = JobStore(TABLE, ddb, POLICY, clock=clock), JobStore(TABLE, ddb, POLICY, clock=clock)
    results = []
    for instance, season in ((a, 2024), (b, 2023)):
        try:
            results.append(instance.create_job(season)["job_id"])
        except JobError as error:
            results.append(error.code)
    assert sum(1 for r in results if r == "job_active") == 1
    assert len(a.list_jobs()) == 1


def test_daily_quota_is_enforced_and_releases_the_lock(store, clock):
    for _ in range(3):
        job = store.create_job(2024)
        store.complete_job(job["job_id"], FAILED, errors=["boom"])
        clock.now += 60
    with pytest.raises(JobError) as error:
        store.create_job(2024)
    assert error.value.status == 429 and error.value.code == "daily_quota_exceeded"
    assert store.get_lock() is None  # a refused request never leaves the lock held
    clock.now += 86_400
    assert store.create_job(2024)["status"] == "QUEUED"  # new UTC day


def test_completed_season_is_not_new_work_unless_reprocess_is_explicit(store):
    job = store.create_job(2024)
    store.start_job(job["job_id"], RACES[:1])
    store.record_race(job["job_id"], "bahrain", RACE_SUCCEEDED, {})
    store.complete_job(job["job_id"], SUCCEEDED, published=True)
    with pytest.raises(JobError) as error:
        store.create_job(2024)
    assert error.value.code == "season_available"
    assert store.create_job(2024, reprocess=True)["reprocess"] is True


# ------------------------------------------------------------------ transitions
def test_status_transitions_and_counters(store):
    job = store.create_job(2024)
    started = store.start_job(job["job_id"], RACES)
    assert started["status"] == RUNNING and started["races_expected"] == 2
    assert store.start_job(job["job_id"], RACES)["status"] == RUNNING  # redelivered plan is idempotent
    store.mark_race_running(job["job_id"], "bahrain")
    after_one = store.record_race(job["job_id"], "bahrain", RACE_SUCCEEDED, {"etl_status": "SUCCEEDED"})
    assert after_one["races_succeeded"] == 1 and after_one["races_failed"] == 0
    after_two = store.record_race(job["job_id"], "chinese", RACE_FAILED, {"error": "source down"})
    assert after_two["races_succeeded"] + after_two["races_failed"] == after_two["races_expected"]
    view = public_job(after_two)
    assert view["race_states"] == {"SUCCEEDED": 1, "FAILED": 1}
    assert [r["race_id"] for r in view["races"]] == ["bahrain", "chinese"]  # round order


def test_a_race_is_counted_once_even_if_its_message_is_redelivered(store):
    job = store.create_job(2024)
    store.start_job(job["job_id"], RACES)
    assert store.record_race(job["job_id"], "bahrain", RACE_SUCCEEDED, {}) is not None
    assert store.record_race(job["job_id"], "bahrain", RACE_SUCCEEDED, {}) is None
    assert store.record_race(job["job_id"], "bahrain", RACE_FAILED, {}) is None
    assert store.get_job(job["job_id"])["races_succeeded"] == 1


def test_finalization_is_claimed_once(store):
    job = store.create_job(2024)
    assert store.claim_finalization(job["job_id"]) is True
    assert store.claim_finalization(job["job_id"]) is False


def test_messages_for_finished_jobs_are_rejected(store):
    job = store.create_job(2024)
    store.complete_job(job["job_id"], FAILED, errors=["x"])
    with pytest.raises(JobInactive):
        store.assert_active(job["job_id"])
    with pytest.raises(JobInactive):
        store.mark_race_running(job["job_id"], "bahrain")


def test_partial_failure_keeps_partial_data_and_allows_retry(store):
    job = store.create_job(2024)
    store.start_job(job["job_id"], RACES)
    store.record_race(job["job_id"], "bahrain", RACE_SUCCEEDED, {})
    store.record_race(job["job_id"], "chinese", RACE_FAILED, {"error": "timeout"})
    store.complete_job(job["job_id"], PARTIAL, errors=["chinese: timeout"], published=True)
    season = store.get_season(2024)
    assert season["status"] == PARTIAL and season["races_available"] == 1 and "active_job_id" not in season
    retry = store.retry_job(job["job_id"])
    assert retry["retry_of"] == job["job_id"] and retry["status"] == "QUEUED"
    assert store.get_season(2024)["retry_count"] == 2


def test_only_failed_or_partial_jobs_can_be_retried(store):
    job = store.create_job(2024)
    with pytest.raises(JobError) as error:
        store.retry_job(job["job_id"])
    assert error.value.code == "job_not_retryable"
    with pytest.raises(JobError) as missing:
        store.retry_job("2024-20260101000000-abcdef")
    assert missing.value.status == 404


def test_failed_reprocess_never_downgrades_an_available_season(store):
    job = store.create_job(2024)
    store.start_job(job["job_id"], RACES[:1])
    store.record_race(job["job_id"], "bahrain", RACE_SUCCEEDED, {})
    store.complete_job(job["job_id"], SUCCEEDED, published=True)
    again = store.create_job(2024, reprocess=True)
    store.complete_job(again["job_id"], FAILED, errors=["source unavailable"])
    season = store.get_season(2024)
    assert season["data_status"] == "AVAILABLE" and season["status"] == "AVAILABLE"
    assert season["last_job_status"] == FAILED and season["races_available"] == 1 and season["published"] is True


# ------------------------------------------------------------------ recovery
def test_stale_job_is_failed_and_lock_released(store, clock):
    job = store.create_job(2024)
    store.start_job(job["job_id"], RACES)
    clock.now += POLICY.heartbeat_stale_s + 1
    actions = store.recover_stale()
    assert actions and "stale" in actions[0]
    failed = store.get_job(job["job_id"])
    assert failed["status"] == FAILED and "no heartbeat" in failed["errors"][0]
    assert store.get_lock() is None
    assert store.create_job(2023)["status"] == "QUEUED"  # processing is not blocked forever


def test_job_exceeding_max_runtime_is_failed_even_with_heartbeats(store, clock):
    job = store.create_job(2024)
    store.start_job(job["job_id"], RACES)
    for _ in range(7):  # heartbeat every 14 min for 98 min
        clock.now += 840
        store.heartbeat(job["job_id"])
    assert store.recover_stale() and store.get_job(job["job_id"])["status"] == FAILED


def test_dangling_lock_of_a_finished_job_is_released(store, ddb):
    job = store.create_job(2024)
    # Simulate a crash between "job completed" and "lock released".
    ddb.update_item(TableName=TABLE, Key={"dataset_id": {"S": f"job#{job['job_id']}"}},
                    UpdateExpression="SET #s = :f", ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={":f": {"S": FAILED}})
    assert store.recover_stale() == [f"released dangling lock of {job['job_id']}"]
    assert store.get_lock() is None


def test_lock_of_another_job_is_never_released(store):
    job = store.create_job(2024)
    assert store.release_lock("2023-20260101000000-abcdef") is False
    assert store.get_lock()["job_id"] == job["job_id"]


# ------------------------------------------------------------------ shared table
def test_job_items_never_look_like_race_runs(store, ddb):
    store.create_job(2024)
    ddb.put_item(TableName=TABLE, Item={"dataset_id": {"S": "2025/monaco"}, "status": {"S": "SUCCEEDED"}})
    assert [i["dataset_id"] for i in scan_race_runs(ddb, TABLE)] == ["2025/monaco"]
    assert is_race_run_key("2024/sao_paulo") and not is_race_run_key("job#2024-x")
    assert not is_race_run_key("season#2024") and not is_race_run_key("lock#season-worker")


def test_mark_season_available_for_the_2025_baseline(store):
    store.mark_season_available(2025, 24, 24, {"passed": 10, "warnings": 1, "failures": 0}, "baseline")
    season = store.get_season(2025)
    assert season["data_status"] == "AVAILABLE" and season["published"] is True and season["races_available"] == 24
    with pytest.raises(JobError):
        store.create_job(2025, reprocess=True)
