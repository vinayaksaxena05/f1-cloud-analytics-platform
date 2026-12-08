"""Season worker end to end on real 2024 data (FastF1 output captured in sample_data/2024).

Real: raw contracts, the unchanged race ETL, DynamoDB job registry (moto), season
validation, static publishing. Faked: FastF1 (fixture files) and the S3 -> Lambda
notification (a storage wrapper runs the ETL when a manifest is written).
"""

from __future__ import annotations

import json
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from app.publish import validate_and_publish
from app.season_worker import SeasonWorker, WorkerSettings
from etl import lake
from etl.extract import EventInfo, ExtractionError, RaceExtract, calendar_csv, session_results_rows
from etl.jobs import FAILED, PARTIAL, SUCCEEDED, JobStore, SeasonPolicy, scan_race_runs
from etl.pipeline import process_race
from etl.retry import TransientError
from etl.status import DynamoStatusStore
from etl.storage import LocalStorage

from conftest import SAMPLE_DATA

TABLE = "runs-test"
FIXTURE = SAMPLE_DATA / "2024" / "chinese"
POLICY = SeasonPolicy(2018, 2025, frozenset({2025}), "2.0.0", 5, 5400, 900)
CHINA = EventInfo(5, "Chinese Grand Prix", "chinese", "chinese", "China", "Shanghai", "2024-04-21", "sprint_qualifying")
# A second "race" re-using the China files under another key, to test multi-race jobs.
MIAMI = EventInfo(6, "Miami Grand Prix", "miami", "miami", "USA", "Miami", "2024-05-05", "sprint_qualifying")


class EventfulStorage(LocalStorage):
    """LocalStorage that runs the race ETL when a raw manifest is written (the S3 notification)."""

    status: DynamoStatusStore | None = None
    etl_runs = 0

    def put(self, key, data, content_type="text/csv", cache_control=None):
        written = super().put(key, data, content_type, cache_control)
        if written and lake.parse_manifest_key(key) and self.status is not None:
            EventfulStorage.etl_runs += 1
            process_race(self, self.status, key)
        return written


def synthetic_telemetry(laps_csv: Path, out: Path, drivers: tuple[str, ...]) -> None:
    """Telemetry samples spanning each driver's fastest lap and the laps around it."""
    import csv
    from etl.parsing import parse_duration
    from etl.telemetry import fastest_laps

    out.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(laps_csv.open(encoding="utf-8")))
    fastest = fastest_laps(laps_csv)
    for driver in drivers:
        laps = [r for r in rows if r["Driver"] == driver and r["LapStartTime"]
                and abs(float(r["LapNumber"]) - fastest[driver]) <= 2]
        start = min(parse_duration(r["LapStartTime"]) for r in laps)
        end = max(parse_duration(r["Time"]) for r in laps)
        lines = ["Time,SessionTime,RPM,Speed,nGear,Throttle,Brake,DRS,Distance"]
        t, i = start, 0
        while t < end:
            h, rem = divmod(t, 3600)
            m, s = divmod(rem, 60)
            session_time = f"0 days {int(h):02d}:{int(m):02d}:{s:09.6f}"
            elapsed = t - start
            eh, erem = divmod(elapsed, 3600)
            em, es = divmod(erem, 60)
            lines.append(f"0 days {int(eh):02d}:{int(em):02d}:{es:09.6f},{session_time},{10000 + i % 2000},"
                         f"{120 + (i * 7) % 200},{1 + i % 8},{(i * 13) % 101},{'True' if i % 20 < 3 else 'False'},"
                         f"{12 if i % 30 < 5 else 1},{i * 18.0}")
            t += 0.25
            i += 1
        (out / f"{driver}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


class FakeSource:
    """Stands in for FastF1Source; counts downloads so resumability can be asserted."""

    def __init__(self, events=(CHINA,), fail_once: set[str] | None = None, transient: set[str] | None = None):
        self.events = list(events)
        self.fail_once = set(fail_once or ())
        self.transient = set(transient or ())
        self.race_calls: list[str] = []

    def describe(self):
        return {"tool": "fake-fastf1", "fastf1_version": "test", "schedule_backend": "ergast"}

    def schedule(self, season):
        return self.events, {"schedule_backend": "ergast", "backend_event_counts": {"ergast": len(self.events)}}

    def race(self, season, event, telemetry, workdir):
        self.race_calls.append(event.race_id)
        if event.race_id in self.transient:
            raise TransientError("connection reset")
        if event.race_id in self.fail_once:
            self.fail_once.discard(event.race_id)
            raise ExtractionError(f"no lap timing data available from the source for {season} {event.event_name}")
        files = {name: (FIXTURE / name).read_bytes() for name in ("laps.csv", "results.csv", "weather.csv")}
        telemetry_dir = None
        if telemetry:
            telemetry_dir = Path(workdir) / "telemetry"
            synthetic_telemetry(FIXTURE / "laps.csv", telemetry_dir, ("VER", "NOR"))
        return RaceExtract(files=files, telemetry_dir=telemetry_dir, provenance={"laps": 1032})

    def session_results(self, season, event, code):
        return (FIXTURE / f"session_{code}_results.csv").read_bytes()


@pytest.fixture
def env(tmp_path):
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(TableName=TABLE, BillingMode="PROVISIONED",
                         ProvisionedThroughput={"ReadCapacityUnits": 5, "WriteCapacityUnits": 5},
                         AttributeDefinitions=[{"AttributeName": "dataset_id", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "dataset_id", "KeyType": "HASH"}])
        lake_storage = EventfulStorage(tmp_path / "lake")
        status = DynamoStatusStore(TABLE, ddb)
        EventfulStorage.status = status
        EventfulStorage.etl_runs = 0
        site = LocalStorage(tmp_path / "site")
        jobs = JobStore(TABLE, ddb, POLICY)
        queue: list[dict] = []
        yield {"ddb": ddb, "lake": lake_storage, "status": status, "site": site, "jobs": jobs, "queue": queue,
               "tmp": tmp_path}


def make_worker(env, source: FakeSource) -> SeasonWorker:
    def finalizer(job):
        return validate_and_publish(env["lake"].root, int(job["season"]), env["lake"], env["site"],
                                    scan_race_runs(env["ddb"], TABLE), "2.0.0")

    def invoke_etl(manifest_key):
        process_race(env["lake"], env["status"], manifest_key)

    return SeasonWorker(env["jobs"], env["lake"], env["status"], lambda: source, env["queue"].extend, invoke_etl,
                        finalizer, WorkerSettings(retry_base_s=0, etl_poll_s=0, etl_wait_s=5), sleep=lambda _: None,
                        workdir=env["tmp"] / "work")


def drain(worker: SeasonWorker, queue: list[dict], final_delivery: bool = False) -> list[str]:
    results = []
    while queue:
        results.append(worker.handle(queue.pop(0), final_delivery=final_delivery))
    return results


def test_full_season_job_extracts_processes_validates_and_publishes(env):
    source = FakeSource()
    worker = make_worker(env, source)
    job = env["jobs"].create_job(2024)
    env["queue"].append({"type": "plan", "job_id": job["job_id"]})
    assert drain(worker, env["queue"]) == ["planned", "SUCCEEDED"]

    done = env["jobs"].get_job(job["job_id"])
    assert done["status"] == SUCCEEDED and done["races_succeeded"] == 1 and done["published"] is True
    race = done["races"]["chinese"]
    assert race["status"] == "SUCCEEDED" and race["etl_status"] == "SUCCEEDED"
    assert race["sessions"] == ["Q", "S"] and race["telemetry"]["lap_traces"] == 2
    assert done["validation"]["failures"] == 0
    assert env["jobs"].get_lock() is None
    season = env["jobs"].get_season(2024)
    assert season["data_status"] == "AVAILABLE" and season["races_available"] == 1

    keys = set(env["lake"].list_keys(""))
    for expected in ("raw/2024/chinese/_manifest.json", "raw/2024/chinese/_provenance.json",
                     "processed/2024/_calendar.csv", "processed/2024/chinese/laps_clean.csv",
                     "curated/2024/race_results/race_id=chinese/data.csv",
                     "curated/2024/session_results/race_id=chinese/data.csv",
                     "curated/2024/driving_style/race_id=chinese/data.csv",
                     "curated/2024/telemetry_laps/race_id=chinese/_index.json",
                     "processed/2024/_season_validation.json"):
        assert expected in keys, expected
    # The ETL ran exactly once, from the S3 notification (no duplicate direct invoke).
    assert EventfulStorage.etl_runs == 1

    site = set(env["site"].list_keys(""))
    for expected in ("summary.json", "standings.json", "races.json", "races/chinese/results.json",
                     "races/chinese/laps/VER.json", "telemetry/chinese/drivers.json", "datasets.json",
                     "datasets/session_results/chinese.json", "validation.json", "manifest.json"):
        assert f"data/v1/2024/{expected}" in site, expected
    standings = json.loads(env["site"].get("data/v1/2024/standings.json"))["data"]
    # One sprint event in the calendar, and its results were ingested: sprint points may be claimed.
    assert standings["sprint_coverage"]["complete"] is True
    ver = next(d for d in standings["drivers_with_sprints"] if d["driver"] == "VER")
    assert ver["gp_points"] == 25 and ver["sprint_points"] == 8 and ver["points"] == 33


def test_s3_keys_are_season_separated(env):
    worker = make_worker(env, FakeSource())
    job = env["jobs"].create_job(2024)
    env["queue"].append({"type": "plan", "job_id": job["job_id"]})
    drain(worker, env["queue"])
    for key in env["lake"].list_keys(""):
        parts = key.split("/")
        assert parts[1] == "2024", key
    for key in env["site"].list_keys(""):
        assert key.startswith("data/v1/2024/"), key


def test_partial_failure_then_resumable_retry(env):
    source = FakeSource(events=(CHINA, MIAMI), fail_once={"miami"})
    worker = make_worker(env, source)
    job = env["jobs"].create_job(2024)
    env["queue"].append({"type": "plan", "job_id": job["job_id"]})
    drain(worker, env["queue"])
    first = env["jobs"].get_job(job["job_id"])
    assert first["status"] == PARTIAL and first["races"]["miami"]["status"] == "FAILED"
    assert "no lap timing data" in first["races"]["miami"]["error"]
    assert env["jobs"].get_season(2024)["data_status"] == PARTIAL
    assert env["site"].sha256_of("data/v1/2024/races/chinese/results.json")  # partial data was published

    retry = env["jobs"].retry_job(job["job_id"])
    env["queue"].append({"type": "plan", "job_id": retry["job_id"]})
    source.race_calls.clear()
    drain(worker, env["queue"])
    second = env["jobs"].get_job(retry["job_id"])
    assert second["status"] == SUCCEEDED
    assert second["races"]["chinese"]["status"] == "SKIPPED"  # completed race not re-downloaded
    assert source.race_calls == ["miami"]
    assert env["jobs"].get_season(2024)["races_available"] == 2


def test_redelivered_race_message_is_not_processed_twice(env):
    source = FakeSource(events=(CHINA, MIAMI))
    worker = make_worker(env, source)
    job = env["jobs"].create_job(2024)
    worker.handle({"type": "plan", "job_id": job["job_id"]})
    message = env["queue"][0]
    assert worker.handle(message) == "SUCCEEDED"
    assert worker.handle(message) == "duplicate"
    assert source.race_calls.count("chinese") == 1
    assert env["jobs"].get_job(job["job_id"])["races_succeeded"] == 1


def test_transient_error_is_redelivered_until_the_final_attempt(env):
    source = FakeSource(transient={"chinese"})
    worker = make_worker(env, source)
    job = env["jobs"].create_job(2024)
    worker.handle({"type": "plan", "job_id": job["job_id"]})
    message = env["queue"].pop(0)
    with pytest.raises(TransientError):
        worker.handle(message, final_delivery=False)       # SQS will redeliver
    assert env["jobs"].get_job(job["job_id"])["races"]["chinese"]["status"] == "RUNNING"
    assert worker.handle(message, final_delivery=True) == "FAILED"
    finished = env["jobs"].get_job(job["job_id"])
    assert finished["status"] == FAILED and "connection reset" in finished["errors"][0]
    assert env["jobs"].get_lock() is None
    assert len(source.race_calls) == 2 * 3  # bounded: 3 in-process attempts per delivery


def test_messages_for_inactive_jobs_and_unknown_races_are_ignored(env):
    worker = make_worker(env, FakeSource())
    job = env["jobs"].create_job(2024)
    worker.handle({"type": "plan", "job_id": job["job_id"]})
    assert worker.handle({"type": "race", "job_id": job["job_id"], "race_id": "atlantis"}) == "ignored_unknown_race"
    env["jobs"].fail_job(job["job_id"], "operator stopped it")
    assert worker.handle(env["queue"].pop(0)) == "ignored_inactive"
    assert worker.handle({"type": "drop_tables", "job_id": job["job_id"]}) == "ignored_unknown"


def test_no_completed_events_fails_the_job_cleanly(env):
    future = EventInfo(1, "Future Grand Prix", "future", "future", "X", "Y", "2999-01-01", "conventional")
    worker = make_worker(env, FakeSource(events=(future,)))
    job = env["jobs"].create_job(2024)
    assert worker.handle({"type": "plan", "job_id": job["job_id"]}) == "failed"
    assert env["jobs"].get_job(job["job_id"])["status"] == FAILED and env["jobs"].get_lock() is None


def test_sprint_and_qualifying_parsing_and_validation():
    sprint, errors = session_results_rows((FIXTURE / "session_S_results.csv").read_bytes(), 2024, 5, "chinese", "S")
    assert not errors and len(sprint) == 20 and sum(r["points"] for r in sprint) == 36
    quali, errors = session_results_rows((FIXTURE / "session_Q_results.csv").read_bytes(), 2024, 5, "chinese", "Q")
    assert not errors and quali[0]["q3_s"] is not None and quali[0]["points"] is None
    broken = (FIXTURE / "session_S_results.csv").read_text(encoding="utf-8").replace(",8.0,", ",80.0,", 1)
    _, errors = session_results_rows(broken.encode(), 2024, 5, "chinese", "S")
    assert any("implausible sprint points" in e for e in errors)


def test_calendar_csv_is_compatible_with_the_2025_calendar_loader(tmp_path):
    from app.apex_api.data import load_calendar

    path = tmp_path / "cal.csv"
    path.write_bytes(calendar_csv([MIAMI, CHINA]))
    calendar = load_calendar(path)
    assert list(calendar) == ["chinese", "miami"]
    assert calendar["chinese"].event_format == "sprint_qualifying" and calendar["chinese"].round == 5


def test_worker_stops_its_trigger_once_no_job_is_active(env):
    idle_calls = []
    worker = make_worker(env, FakeSource())
    worker.on_idle = lambda: idle_calls.append(True)
    job = env["jobs"].create_job(2024)
    worker.handle({"type": "plan", "job_id": job["job_id"]})
    assert idle_calls == []  # job still running
    worker.handle(env["queue"].pop(0))
    assert idle_calls == [True] and env["jobs"].get_lock() is None
