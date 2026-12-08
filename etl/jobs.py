"""Season-processing jobs: registry, concurrency control and state transitions.

Jobs share the existing DynamoDB status table (no new database). Race runs keep
their ``<season>/<race_id>`` keys; job-related items use prefixed keys that can
never collide with them:

    job#<job_id>          one item per job (status, timestamps, per-race progress)
    season#<season>       season registry (availability, last job, locations)
    lock#season-worker    the single active-job lock (lease-based)
    quota#<YYYY-MM-DD>    global job submissions per UTC day

Concurrency control is done entirely with conditional writes:

* the lock admits one active job at a time and expires after a lease, so a
  crashed job can never block processing forever;
* per-race results are recorded with a condition on the race's current state,
  so a redelivered SQS message cannot count a race twice;
* the counters are updated in the same atomic write, and exactly one worker
  observes ``succeeded + failed == expected`` and finalises the job.

Job states:  QUEUED -> RUNNING -> SUCCEEDED | PARTIAL | FAILED
Race states: PENDING -> RUNNING -> SUCCEEDED | SKIPPED | REJECTED | FAILED
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from etl.retry import with_retry
from etl.status import DynamoStatusStore, utc_now_iso

QUEUED, RUNNING = "QUEUED", "RUNNING"
SUCCEEDED, PARTIAL, FAILED = "SUCCEEDED", "PARTIAL", "FAILED"
ACTIVE_JOB_STATES = frozenset({QUEUED, RUNNING})
FINAL_JOB_STATES = frozenset({SUCCEEDED, PARTIAL, FAILED})

RACE_PENDING, RACE_RUNNING = "PENDING", "RUNNING"
RACE_SUCCEEDED, RACE_SKIPPED, RACE_REJECTED, RACE_FAILED = "SUCCEEDED", "SKIPPED", "REJECTED", "FAILED"
RACE_DONE_OK = frozenset({RACE_SUCCEEDED, RACE_SKIPPED})
RACE_DONE_BAD = frozenset({RACE_REJECTED, RACE_FAILED})

# Season registry states (absence of an item = NOT_PROCESSED).
SEASON_NOT_PROCESSED, SEASON_AVAILABLE = "NOT_PROCESSED", "AVAILABLE"

LOCK_KEY = "lock#season-worker"
# The shared table is provisioned at 2 RCU / 2 WCU (always-free tier) and a job item
# can reach ~8 KB, so throttling is expected in bursts: retry longer than the ETL does.
_PATIENT = {"attempts": 6, "base_delay_s": 0.5, "max_delay_s": 8.0}
_RACE_RUN_KEY = re.compile(r"^\d{4}/[a-z0-9_]+$")
_JOB_ID = re.compile(r"^\d{4}-\d{14}-[0-9a-f]{6}$")
MAX_STORED_ERRORS = 10


class JobError(Exception):
    """A request the registry refuses; ``code`` and ``status`` map to the HTTP API."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class SeasonPolicy:
    min_season: int
    max_season: int
    protected: frozenset[int]
    pipeline_version: str
    max_jobs_per_day: int = 3
    max_job_runtime_s: int = 5400
    heartbeat_stale_s: int = 900

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "SeasonPolicy":
        seasons, jobs = config["seasons"], config["jobs"]
        return cls(
            min_season=int(seasons["min_season"]), max_season=int(seasons["max_season"]),
            protected=frozenset(int(s) for s in seasons.get("protected", [])),
            pipeline_version=str(seasons["pipeline_version"]),
            max_jobs_per_day=int(jobs["max_jobs_per_day"]), max_job_runtime_s=int(jobs["max_job_runtime_s"]),
            heartbeat_stale_s=int(jobs["heartbeat_stale_s"]),
        )

    def supported(self) -> list[int]:
        return list(range(self.max_season, self.min_season - 1, -1))

    def validate(self, season: Any) -> int:
        """Return the season as an int, or raise. Only allow-listed years are ever accepted."""
        if isinstance(season, bool) or not isinstance(season, int):
            raise JobError(400, "invalid_season", "season must be an integer year")
        if not self.min_season <= season <= self.max_season:
            raise JobError(400, "unsupported_season",
                           f"season must be between {self.min_season} and {self.max_season}")
        return season


def is_race_run_key(key: str) -> bool:
    """True for the ETL's per-race run items (``2025/monaco``), false for job items."""
    return bool(_RACE_RUN_KEY.match(key))


def new_job_id(season: int, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return f"{season}-{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"


def valid_job_id(job_id: str) -> bool:
    return bool(_JOB_ID.match(job_id))


def season_locations(season: int) -> dict[str, str]:
    """Deterministic, server-constructed dataset locations for a season."""
    return {
        "raw": f"raw/{season}/", "processed": f"processed/{season}/",
        "curated": f"curated/{season}/", "published": f"data/v1/{season}/",
    }


def job_outcome(succeeded: int, failed: int) -> str:
    if failed == 0:
        return SUCCEEDED
    return PARTIAL if succeeded else FAILED


class JobStore:
    """DynamoDB-backed job registry (low-level client, same conventions as DynamoStatusStore)."""

    def __init__(self, table_name: str, dynamodb_client, policy: SeasonPolicy, clock=time.time):
        self.table = table_name
        self.ddb = dynamodb_client
        self.policy = policy
        self.clock = clock

    # -- low-level helpers ------------------------------------------------------
    _to = staticmethod(DynamoStatusStore._to_attr)
    _from = staticmethod(DynamoStatusStore._from_attr)

    def _get(self, key: str, consistent: bool = True) -> dict[str, Any] | None:
        response = with_retry(lambda: self.ddb.get_item(
            TableName=self.table, Key={"dataset_id": {"S": key}}, ConsistentRead=consistent),
            description="dynamodb:GetItem", **_PATIENT)
        item = response.get("Item")
        return {k: self._from(v) for k, v in item.items()} if item else None

    def _update(self, key: str, expression: str, values: dict[str, Any], names: dict[str, str] | None = None,
                condition: str | None = None, return_new: bool = False) -> dict[str, Any] | None:
        from botocore.exceptions import ClientError

        kwargs: dict[str, Any] = {
            "TableName": self.table, "Key": {"dataset_id": {"S": key}}, "UpdateExpression": expression,
            "ExpressionAttributeValues": {k: self._to(v) for k, v in values.items()},
        }
        if names:
            kwargs["ExpressionAttributeNames"] = names
        if condition:
            kwargs["ConditionExpression"] = condition
        if return_new:
            kwargs["ReturnValues"] = "ALL_NEW"
        try:
            response = with_retry(lambda: self.ddb.update_item(**kwargs), description="dynamodb:UpdateItem", **_PATIENT)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConditionFailed(key) from exc
            raise
        if return_new:
            return {k: self._from(v) for k, v in response.get("Attributes", {}).items()}
        return None

    def _scan_prefix(self, prefix: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        paginator = self.ddb.get_paginator("scan")
        for page in paginator.paginate(
                TableName=self.table, FilterExpression="begins_with(dataset_id, :p)",
                ExpressionAttributeValues={":p": {"S": prefix}}):
            items += [{k: self._from(v) for k, v in item.items()} for item in page["Items"]]
        return items

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    # -- reads -------------------------------------------------------------------
    def get_job(self, job_id: str, consistent: bool = True) -> dict[str, Any] | None:
        # Browser polling uses eventually consistent reads (half the read capacity).
        return self._get(f"job#{job_id}", consistent)

    def get_season(self, season: int) -> dict[str, Any] | None:
        return self._get(f"season#{season}")

    def get_lock(self) -> dict[str, Any] | None:
        return self._get(LOCK_KEY)

    def list_jobs(self, season: int | None = None, limit: int = 20) -> list[dict[str, Any]]:
        jobs = self._scan_prefix("job#")
        if season is not None:
            jobs = [job for job in jobs if job.get("season") == season]
        return sorted(jobs, key=lambda job: job.get("requested_at", ""), reverse=True)[:limit]

    def list_seasons(self) -> dict[int, dict[str, Any]]:
        return {int(item["season"]): item for item in self._scan_prefix("season#")}

    # -- lock and quota ------------------------------------------------------------
    def _acquire_lock(self, job_id: str, season: int) -> None:
        now = self.clock()
        try:
            self._update(
                LOCK_KEY,
                "SET item_type = :t, job_id = :j, season = :s, acquired_at = :iso, lease_expires_at = :lease",
                {":t": "lock", ":j": job_id, ":s": season, ":iso": self._now_iso(),
                 ":lease": int(now + self.policy.max_job_runtime_s), ":now": int(now)},
                condition="attribute_not_exists(dataset_id) OR lease_expires_at < :now",
            )
        except ConditionFailed:
            lock = self.get_lock() or {}
            raise JobError(409, "job_active", "another season-processing job is active; wait for it to finish",
                           {"active_job_id": lock.get("job_id"), "active_season": lock.get("season")}) from None

    def release_lock(self, job_id: str) -> bool:
        from botocore.exceptions import ClientError
        try:
            with_retry(lambda: self.ddb.delete_item(
                TableName=self.table, Key={"dataset_id": {"S": LOCK_KEY}},
                ConditionExpression="job_id = :j", ExpressionAttributeValues={":j": {"S": job_id}}),
                description="dynamodb:DeleteItem lock")
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False  # someone else's lock (or already released): never delete it
            raise

    def _consume_quota(self) -> int:
        day = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%d")
        try:
            item = self._update(
                f"quota#{day}", "SET item_type = :t ADD submissions :one",
                {":t": "quota", ":one": 1, ":max": self.policy.max_jobs_per_day},
                condition="attribute_not_exists(submissions) OR submissions < :max", return_new=True)
        except ConditionFailed:
            raise JobError(429, "daily_quota_exceeded",
                           f"at most {self.policy.max_jobs_per_day} season jobs may be started per UTC day") from None
        return int(item["submissions"]) if item else 0

    # -- create ----------------------------------------------------------------------
    def create_job(self, season: Any, *, reprocess: bool = False, include_telemetry: bool = True,
                   retry_of: str | None = None) -> dict[str, Any]:
        season = self.policy.validate(season)
        if season in self.policy.protected:
            raise JobError(409, "season_protected",
                           f"season {season} is the protected verified baseline and cannot be reprocessed")
        self.recover_stale()
        registry = self.get_season(season) or {}
        if registry.get("data_status") == SEASON_AVAILABLE and not reprocess:
            raise JobError(409, "season_available",
                           f"season {season} is already processed; request an explicit reprocess to run it again",
                           {"last_job_id": registry.get("last_job_id")})
        job_id = new_job_id(season, datetime.fromtimestamp(self.clock(), timezone.utc))
        self._acquire_lock(job_id, season)
        try:
            self._consume_quota()
            now_iso = self._now_iso()
            job = {
                "item_type": "job", "job_id": job_id, "season": season, "status": QUEUED,
                "requested_at": now_iso, "heartbeat_at": now_iso, "started_at": None, "completed_at": None,
                "pipeline_version": self.policy.pipeline_version, "reprocess": bool(reprocess),
                "include_telemetry": bool(include_telemetry), "retry_of": retry_of,
                "races_expected": None, "races_succeeded": 0, "races_failed": 0, "races": {},
                "validation": None, "errors": [], "dataset_locations": season_locations(season),
            }
            names = {f"#a{i}": key for i, key in enumerate(job)}
            values = {f":v{i}": value for i, value in enumerate(job.values())}
            self._update(f"job#{job_id}", "SET " + ", ".join(f"#a{i} = :v{i}" for i in range(len(job))),
                         values, names, condition="attribute_not_exists(dataset_id)")
            self._update(
                f"season#{season}",
                "SET item_type = :t, season = :s, #st = :queued, active_job_id = :j, last_job_id = :j, "
                "last_requested_at = :now, pipeline_version = :pv, dataset_locations = :loc "
                "ADD retry_count :one",
                {":t": "season", ":s": season, ":queued": QUEUED, ":j": job_id, ":now": now_iso,
                 ":pv": self.policy.pipeline_version, ":loc": season_locations(season), ":one": 1},
                {"#st": "status"})
        except Exception:
            self.release_lock(job_id)
            raise
        return self.get_job(job_id) or job

    def retry_job(self, job_id: str) -> dict[str, Any]:
        previous = self.get_job(job_id)
        if previous is None:
            raise JobError(404, "job_not_found", f"job {job_id} not found")
        if previous.get("status") not in {FAILED, PARTIAL}:
            raise JobError(409, "job_not_retryable", "only FAILED or PARTIAL jobs can be retried")
        # Completed races are skipped by the worker (resumable); only the rest is redone.
        return self.create_job(previous["season"], reprocess=False,
                               include_telemetry=bool(previous.get("include_telemetry", True)), retry_of=job_id)

    # -- worker transitions ------------------------------------------------------------
    def assert_active(self, job_id: str) -> dict[str, Any]:
        job = self.get_job(job_id)
        if job is None or job.get("status") not in ACTIVE_JOB_STATES:
            raise JobInactive(job_id, (job or {}).get("status"))
        return job

    def heartbeat(self, job_id: str) -> None:
        try:
            self._update(f"job#{job_id}", "SET heartbeat_at = :now", {":now": self._now_iso(),
                                                                      ":running": RUNNING, ":queued": QUEUED},
                         {"#st": "status"}, condition="#st IN (:queued, :running)")
        except ConditionFailed:
            raise JobInactive(job_id, None) from None

    def start_job(self, job_id: str, races: list[dict[str, Any]]) -> dict[str, Any]:
        """QUEUED -> RUNNING with the planned race list (idempotent for a redelivered plan message)."""
        now_iso = self._now_iso()
        race_map = {race["race_id"]: {"status": RACE_PENDING, "round": race["round"], "name": race["name"],
                                      "event_format": race.get("event_format")} for race in races}
        try:
            job = self._update(
                f"job#{job_id}",
                "SET #st = :running, started_at = :now, heartbeat_at = :now, races_expected = :n, races = :races",
                {":running": RUNNING, ":queued": QUEUED, ":now": now_iso, ":n": len(races), ":races": race_map},
                {"#st": "status"}, condition="#st = :queued", return_new=True)
        except ConditionFailed:
            current = self.get_job(job_id)
            if current and current.get("status") == RUNNING:
                return current  # plan already applied by an earlier delivery
            raise JobInactive(job_id, (current or {}).get("status")) from None
        season = int(job["season"])
        self._update(f"season#{season}", "SET #st = :running, last_started_at = :now, races_expected = :n",
                     {":running": RUNNING, ":now": now_iso, ":n": len(races)}, {"#st": "status"})
        return job

    def mark_race_running(self, job_id: str, race_id: str) -> None:
        try:
            self._update(
                f"job#{job_id}",
                "SET races.#r.#rs = :running, races.#r.started_at = :now, heartbeat_at = :now",
                {":running": RACE_RUNNING, ":pending": RACE_PENDING, ":job_running": RUNNING, ":now": self._now_iso()},
                {"#r": race_id, "#rs": "status", "#st": "status"},
                condition="#st = :job_running AND races.#r.#rs IN (:pending, :running)")
        except ConditionFailed:
            raise JobInactive(job_id, None) from None

    def record_race(self, job_id: str, race_id: str, status: str, details: dict[str, Any]) -> dict[str, Any] | None:
        """Record a race's final state once. Returns the updated job, or None if already recorded."""
        if status not in RACE_DONE_OK | RACE_DONE_BAD:
            raise ValueError(f"not a final race state: {status}")
        ok, bad = int(status in RACE_DONE_OK), int(status in RACE_DONE_BAD)
        entry_sets = ", ".join(f"races.#r.#d{i} = :d{i}" for i in range(len(details)))
        names = {"#r": race_id, "#rs": "status", **{f"#d{i}": key for i, key in enumerate(details)}}
        values = {":final": status, ":pending": RACE_PENDING, ":running": RACE_RUNNING, ":now": self._now_iso(),
                  ":ok": ok, ":bad": bad, **{f":d{i}": value for i, value in enumerate(details.values())}}
        try:
            return self._update(
                f"job#{job_id}",
                "SET races.#r.#rs = :final, races.#r.finished_at = :now, heartbeat_at = :now"
                + (f", {entry_sets}" if entry_sets else "") + " ADD races_succeeded :ok, races_failed :bad",
                values, names, condition="races.#r.#rs IN (:pending, :running)", return_new=True)
        except ConditionFailed:
            return None  # duplicate delivery: already counted

    def claim_finalization(self, job_id: str) -> bool:
        try:
            self._update(f"job#{job_id}", "SET finalizing_at = :now, heartbeat_at = :now",
                         {":now": self._now_iso()}, condition="attribute_not_exists(finalizing_at)")
            return True
        except ConditionFailed:
            return False

    def complete_job(self, job_id: str, status: str, *, validation: dict[str, Any] | None = None,
                     errors: list[str] | None = None, published: bool = False) -> dict[str, Any]:
        if status not in FINAL_JOB_STATES:
            raise ValueError(f"not a final job state: {status}")
        now_iso = self._now_iso()
        errors = [str(error)[:500] for error in (errors or [])][:MAX_STORED_ERRORS]
        job = self._update(
            f"job#{job_id}", "SET #st = :st, completed_at = :now, heartbeat_at = :now, validation = :val, "
                             "errors = list_append(if_not_exists(errors, :empty), :errs), published = :pub",
            {":st": status, ":now": now_iso, ":val": validation, ":errs": errors, ":empty": [],
             ":pub": published}, {"#st": "status"}, return_new=True)
        season = int(job["season"])
        succeeded = int(job.get("races_succeeded", 0))
        previous = self.get_season(season) or {}
        # The registry describes the season's *data*. A failed reprocess never
        # downgrades a season that already had published data: per-race outputs
        # are written only on success, so the earlier results are still intact.
        previous_data = previous.get("data_status")
        if status == SUCCEEDED:
            data_status = SEASON_AVAILABLE
        elif previous_data == SEASON_AVAILABLE:
            data_status = SEASON_AVAILABLE
        elif status == PARTIAL:
            data_status = PARTIAL
        else:
            data_status = previous_data or FAILED
        summary = None
        if validation:
            summary = {key: validation.get(key) for key in ("passed", "warnings", "failures") if key in validation}
        races_available = succeeded if status != FAILED else int(previous.get("races_available") or 0)
        self._update(
            f"season#{season}",
            "SET #st = :st, data_status = :ds, last_job_status = :js, last_completed_at = :now, "
            "races_available = :ok, races_expected = :n, validation_summary = :val, error_summary = :errs, "
            "published = :pub REMOVE active_job_id",
            {":st": data_status, ":ds": data_status, ":js": status, ":now": now_iso, ":ok": races_available,
             ":n": job.get("races_expected"), ":val": summary, ":errs": job.get("errors", [])[:3],
             ":pub": published or bool(previous.get("published"))}, {"#st": "status"})
        self.release_lock(job_id)
        return job

    def fail_job(self, job_id: str, reason: str) -> dict[str, Any] | None:
        job = self.get_job(job_id)
        if job is None or job.get("status") in FINAL_JOB_STATES:
            if job is not None:
                self.release_lock(job_id)
            return job
        return self.complete_job(job_id, FAILED, errors=[reason])

    # -- recovery -------------------------------------------------------------------------
    def recover_stale(self) -> list[str]:
        """Fail the active job if its lease or heartbeat expired; release dangling locks.

        Safe to call often (the API calls it on reads). Returns human-readable actions.
        """
        actions: list[str] = []
        lock = self.get_lock()
        if not lock:
            return actions
        job_id = lock.get("job_id", "")
        job = self.get_job(job_id)
        now = self.clock()
        if job is None or job.get("status") in FINAL_JOB_STATES:
            if self.release_lock(job_id):
                actions.append(f"released dangling lock of {job_id}")
            return actions
        heartbeat = _parse_iso(job.get("heartbeat_at")) or _parse_iso(job.get("requested_at")) or now
        if now - heartbeat > self.policy.heartbeat_stale_s:
            self.fail_job(job_id, f"stale: no heartbeat for {int(now - heartbeat)} s (worker crashed or timed out)")
            actions.append(f"failed stale job {job_id}")
        elif float(lock.get("lease_expires_at", 0)) < now:
            self.fail_job(job_id, f"exceeded the maximum job runtime of {self.policy.max_job_runtime_s} s")
            actions.append(f"failed over-time job {job_id}")
        return actions

    def mark_season_available(self, season: int, races_available: int, races_expected: int,
                              validation_summary: dict[str, Any] | None, note: str) -> None:
        """Operator action: register an already-processed season (used for the 2025 baseline)."""
        self._update(
            f"season#{season}",
            "SET item_type = :t, season = :s, #st = :st, data_status = :st, races_available = :ok, races_expected = :n, "
            "validation_summary = :val, dataset_locations = :loc, pipeline_version = :pv, published = :pub, "
            "last_completed_at = :now, note = :note",
            {":t": "season", ":s": season, ":st": SEASON_AVAILABLE, ":ok": races_available, ":n": races_expected,
             ":val": validation_summary, ":loc": season_locations(season), ":pv": self.policy.pipeline_version,
             ":pub": True, ":now": self._now_iso(), ":note": note}, {"#st": "status"})


class ConditionFailed(Exception):
    pass


class JobInactive(Exception):
    """The job is no longer QUEUED/RUNNING (finished, failed, or recovered as stale)."""

    def __init__(self, job_id: str, status: str | None):
        super().__init__(f"job {job_id} is not active (status={status})")
        self.job_id = job_id
        self.status = status


def _parse_iso(value: Any) -> float | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    """The job as returned by the API: progress only from recorded facts, never invented."""
    races = job.get("races") or {}
    by_state: dict[str, int] = {}
    for race in races.values():
        by_state[race.get("status", "UNKNOWN")] = by_state.get(race.get("status", "UNKNOWN"), 0) + 1
    ordered = sorted(({"race_id": race_id, **race} for race_id, race in races.items()),
                     key=lambda race: race.get("round") or 0)
    return {
        "job_id": job.get("job_id"), "season": job.get("season"), "status": job.get("status"),
        "requested_at": job.get("requested_at"), "started_at": job.get("started_at"),
        "completed_at": job.get("completed_at"), "heartbeat_at": job.get("heartbeat_at"),
        "pipeline_version": job.get("pipeline_version"), "reprocess": job.get("reprocess"),
        "include_telemetry": job.get("include_telemetry"), "retry_of": job.get("retry_of"),
        "races_expected": job.get("races_expected"), "races_succeeded": job.get("races_succeeded", 0),
        "races_failed": job.get("races_failed", 0), "race_states": by_state, "races": ordered,
        "validation": job.get("validation"), "errors": job.get("errors") or [],
        "dataset_locations": job.get("dataset_locations"), "published": job.get("published", False),
        "finalizing": bool(job.get("finalizing_at")) and job.get("status") in ACTIVE_JOB_STATES,
    }


__all__ = [
    "JobStore", "SeasonPolicy", "JobError", "JobInactive", "public_job", "is_race_run_key", "job_outcome",
    "valid_job_id", "season_locations", "utc_now_iso",
]


def scan_race_runs(dynamodb_client, table: str) -> list[dict[str, Any]]:
    """Every per-race ETL run item (job/season/lock/quota items excluded)."""
    items: list[dict[str, Any]] = []
    for page in dynamodb_client.get_paginator("scan").paginate(TableName=table):
        items += [DynamoStatusStore._from_attr({"M": item}) for item in page["Items"]
                  if is_race_run_key(item["dataset_id"]["S"])]
    return items
