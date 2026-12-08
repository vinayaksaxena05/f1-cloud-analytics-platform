"""Season worker: plan -> one message per race -> finalize.

Runtime-agnostic. ``app/worker_handler.py`` runs it in Lambda (SQS event source,
maximum concurrency 2); the same class could be driven by an EC2 poller (see
docs/ec2-worker.md). Every input is server-constructed: the season comes from a
validated job record, races from the season's own schedule, and all S3 keys from
``etl.lake``. No message field is ever used as a path, command or code.

Per race:
 1. skip it if its raw manifest exists and the ETL already SUCCEEDED for exactly
    that input (resumable and idempotent: no re-download, no rewrite);
 2. otherwise extract with FastF1, validate against the raw contracts, upload the
    files and the manifest last - the manifest triggers the UNCHANGED race ETL;
 3. wait for the ETL's run record for that input fingerprint;
 4. add sprint/qualifying classifications and telemetry metrics (non-fatal);
 5. record the race's final state once (conditional write) and, if it was the
    last race, finalize: season validation, static publish, job completion.

Failure policy: transient network errors are retried in-process (bounded); a race
that still fails is recorded FAILED and the job continues with the other races.
A crash or timeout leaves the SQS message to be redelivered (at most
``maxReceiveCount``), after which the stale-job recovery fails the job.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from etl import lake
from etl.extract import (
    EventInfo, ExtractionError, RaceSource, calendar_csv, completed_events, session_results_rows,
)
from etl.ingest import publish_raw
from etl.jobs import (
    FAILED, RACE_DONE_BAD, RACE_DONE_OK, RACE_FAILED, RACE_REJECTED, RACE_SKIPPED, RACE_SUCCEEDED,
    JobInactive, JobStore, job_outcome,
)
from etl.retry import TransientError, is_transient
from etl.schemas import DRIVING_STYLE_SCHEMA, SESSION_RESULTS_SCHEMA
from etl.status import REJECTED, SUCCEEDED, StatusStore, utc_now_iso
from etl.storage import ObjectNotFound, Storage
from etl.transform import RaceContext
from etl.validation import DataValidationError, check_unique

logger = logging.getLogger("f1cap.worker")

TRACE_POINTS = 900


@dataclass(frozen=True)
class WorkerSettings:
    max_raw_bytes: int = 20 * 1024 * 1024
    race_attempts: int = 3
    etl_wait_s: float = 120.0
    etl_poll_s: float = 3.0
    retry_base_s: float = 5.0
    pipeline_version: str = ""


class SeasonWorker:
    def __init__(self, jobs: JobStore, lake_storage: Storage, status_store: StatusStore,
                 source_factory: Callable[[], RaceSource], enqueue: Callable[[list[dict[str, Any]]], None],
                 invoke_etl: Callable[[str], None], finalizer: Callable[[dict[str, Any]], dict[str, Any]],
                 settings: WorkerSettings = WorkerSettings(), sleep: Callable[[float], None] = time.sleep,
                 workdir: Path | None = None, on_idle: Callable[[], None] | None = None):
        self.jobs = jobs
        self.lake = lake_storage
        self.status = status_store
        self.source_factory = source_factory
        self._source: RaceSource | None = None
        self.enqueue = enqueue
        self.invoke_etl = invoke_etl
        self.finalizer = finalizer
        self.s = settings
        self.sleep = sleep
        self.workdir = Path(workdir or tempfile.gettempdir()) / "f1cap-worker"
        self.on_idle = on_idle

    @property
    def source(self) -> RaceSource:
        if self._source is None:
            self._source = self.source_factory()
        return self._source

    # ------------------------------------------------------------------ dispatch
    def handle(self, message: dict[str, Any], final_delivery: bool = False) -> str:
        result = self._dispatch(message, final_delivery)
        if self.on_idle and self.jobs.get_lock() is None:
            self.on_idle()  # no active job: stop the trigger so nothing polls or runs between jobs
        return result

    def _dispatch(self, message: dict[str, Any], final_delivery: bool) -> str:
        kind, job_id = message.get("type"), str(message.get("job_id", ""))
        try:
            if kind == "plan":
                return self.plan(job_id)
            if kind == "race":
                return self.race(job_id, str(message.get("race_id", "")), final_delivery)
            if kind == "finalize":
                return self.finalize(job_id)
        except JobInactive as exc:
            logger.info("message for inactive job ignored", extra={"job_id": job_id, "status": exc.status})
            return "ignored_inactive"
        logger.warning("unknown message type ignored", extra={"type": kind})
        return "ignored_unknown"

    def _with_attempts(self, description: str, operation: Callable[[], Any]) -> Any:
        for attempt in range(1, self.s.race_attempts + 1):
            try:
                return operation()
            except Exception as exc:
                if not is_transient(exc) or attempt == self.s.race_attempts:
                    raise
                delay = self.s.retry_base_s * 2 ** (attempt - 1)
                logger.warning("transient failure, retrying", extra={"operation": description, "attempt": attempt,
                                                                    "delay_s": delay, "error": repr(exc)})
                self.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------------ plan
    def plan(self, job_id: str) -> str:
        job = self.jobs.assert_active(job_id)
        season = int(job["season"])
        try:
            events, provenance = self._with_attempts("schedule", lambda: self.source.schedule(season))
        except Exception as exc:  # noqa: BLE001 - recorded on the job, never swallowed silently
            self.jobs.complete_job(job_id, FAILED, errors=[f"schedule unavailable: {exc}"])
            return "failed"
        events = completed_events(events)
        if not events:
            self.jobs.complete_job(job_id, FAILED, errors=[f"no completed events found for {season}"])
            return "failed"
        self.lake.put(lake.calendar_key(season), calendar_csv(events))
        self.lake.put(f"processed/{season}/_calendar_provenance.json",
                      json.dumps({**provenance, **self.source.describe(), "events": len(events)},
                                 indent=2, sort_keys=True).encode(), "application/json")
        self.jobs.start_job(job_id, [{**e.as_dict(), "name": e.event_name} for e in events])
        self.enqueue([{"type": "race", "job_id": job_id, "race_id": e.race_id} for e in events])
        logger.info("job planned", extra={"job_id": job_id, "season": season, "races": len(events)})
        return "planned"

    # ------------------------------------------------------------------ race
    def _event(self, season: int, race_id: str) -> EventInfo:
        rows = csv.DictReader(io.StringIO(self.lake.get(lake.calendar_key(season)).decode("utf-8")))
        for row in rows:
            if lake.slugify_race(row["Race"]) == race_id:
                return EventInfo(round=int(row["RoundNumber"]), event_name=row["EventName"], race_id=race_id,
                                 folder=row["Race"], country=row["Country"], location=row["Location"],
                                 event_date=row["EventDate"][:10], event_format=row["EventFormat"])
        raise ExtractionError(f"race {race_id} is not in the {season} calendar")

    def race(self, job_id: str, race_id: str, final_delivery: bool) -> str:
        job = self.jobs.assert_active(job_id)
        entry = (job.get("races") or {}).get(race_id)
        if entry is None:
            logger.warning("race not part of job", extra={"job_id": job_id, "race_id": race_id})
            return "ignored_unknown_race"
        if entry.get("status") in RACE_DONE_OK | RACE_DONE_BAD:
            return "duplicate"
        self.jobs.mark_race_running(job_id, race_id)
        season = int(job["season"])
        started = time.monotonic()
        workdir = self.workdir / f"{season}-{race_id}"
        try:
            event = self._event(season, race_id)
            status, details = self._process_race(job, event, workdir)
        except (ExtractionError, DataValidationError) as exc:
            status, details = RACE_FAILED, {"error": str(exc)[:500]}
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, (TransientError,)) or is_transient(exc):
                if not final_delivery:
                    raise  # let SQS redeliver the message (bounded by maxReceiveCount)
            logger.exception("race failed", extra={"job_id": job_id, "race_id": race_id})
            status, details = RACE_FAILED, {"error": f"{type(exc).__name__}: {str(exc)[:450]}"}
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
            clear = getattr(self._source, "clear_cache", None)
            if clear:
                clear()  # bound /tmp usage; S3 raw/ is the durable cache
        details["duration_s"] = round(time.monotonic() - started, 1)
        updated = self.jobs.record_race(job_id, race_id, status, details)
        logger.info("race recorded", extra={"job_id": job_id, "race_id": race_id, "status": status})
        if updated and int(updated.get("races_succeeded", 0)) + int(updated.get("races_failed", 0)) \
                >= int(updated.get("races_expected") or 0):
            self.finalize(job_id)
        return status

    def _process_race(self, job: dict[str, Any], event: EventInfo, workdir: Path) -> tuple[str, dict[str, Any]]:
        season, race_id = int(job["season"]), event.race_id
        reprocess, want_telemetry = bool(job.get("reprocess")), bool(job.get("include_telemetry", True))
        dataset_id = f"{season}/{race_id}"
        manifest_key = lake.manifest_key(season, race_id)
        details: dict[str, Any] = {"warnings": []}
        ctx = RaceContext(season=season, round=event.round, race_id=race_id)

        existing = self._manifest(manifest_key)
        run = self.status.get(dataset_id)
        already_done = (existing is not None and run is not None and run.get("status") == SUCCEEDED
                        and run.get("input_fingerprint") == existing.fingerprint())
        need_telemetry = want_telemetry and (reprocess or not self._exists(
            lake.curated_key(season, "driving_style", race_id)))
        need_sessions = reprocess or not self._exists(lake.curated_key(season, "session_results", race_id))

        if already_done and not reprocess and not need_telemetry and not need_sessions:
            return RACE_SKIPPED, {"etl_status": SUCCEEDED, "note": "already processed (no download)"}

        extract = None
        if not already_done or reprocess or need_telemetry:
            workdir.mkdir(parents=True, exist_ok=True)
            extract = self._with_attempts(
                f"extract {dataset_id}", lambda: self.source.race(season, event, need_telemetry, workdir))
            result = publish_raw(self.lake, season, race_id, event.round, event.event_date, extract.files,
                                 {**self.source.describe(), "event_name": event.event_name,
                                  "event_format": event.event_format}, self.s.max_raw_bytes)
            if result.errors:
                return RACE_REJECTED, {"error": "; ".join(result.errors)[:500], "stage": "raw contract"}
            self.lake.put(lake.provenance_key(season, race_id), json.dumps({
                "job_id": job["job_id"], "extracted_at": utc_now_iso(), "source": self.source.describe(),
                "event": event.as_dict(), "extract": extract.provenance, "uploaded": result.uploaded,
            }, indent=2, sort_keys=True, default=str).encode(), "application/json")
            details["raw_uploaded"] = len(result.uploaded)
            manifest_written = manifest_key in result.uploaded
        else:
            manifest_written = False

        etl_status, etl_errors = self._await_etl(dataset_id, manifest_key, manifest_written)
        details["etl_status"] = etl_status
        if etl_status == REJECTED:
            return RACE_REJECTED, {**details, "error": "; ".join(etl_errors)[:500] or "rejected by the race ETL"}
        if etl_status != SUCCEEDED:
            raise TransientError(f"race ETL did not succeed for {dataset_id} (status {etl_status}): {etl_errors[:2]}")

        if need_sessions:
            details["sessions"] = self._sessions(season, event, ctx, details["warnings"])
        if need_telemetry and extract is not None and extract.telemetry_dir is not None:
            details["telemetry"] = self._telemetry(season, event, ctx, extract, workdir, details["warnings"])
        details["warnings"] = details["warnings"][:5]
        return (RACE_SUCCEEDED if (extract is not None or reprocess) else RACE_SKIPPED), details

    def _manifest(self, key: str) -> lake.Manifest | None:
        try:
            return lake.Manifest.from_json(self.lake.get(key))
        except ObjectNotFound:
            return None
        except ValueError:
            return None  # an unreadable manifest is replaced by a fresh extraction

    def _exists(self, key: str) -> bool:
        return self.lake.sha256_of(key) is not None

    def _await_etl(self, dataset_id: str, manifest_key: str, manifest_written: bool) -> tuple[str, list[str]]:
        """Wait for the ETL run for the *current* manifest.

        A freshly written manifest fires the S3 notification, so the worker only
        waits. An unchanged manifest is not rewritten and fires nothing, so the
        worker invokes the ETL directly (same payload as scripts/replay_dlq.py).
        If an expected event has produced nothing by half-time, it invokes once.
        """
        manifest = self._manifest(manifest_key)
        if manifest is None:
            return "MISSING_MANIFEST", ["manifest not found after upload"]
        fingerprint = manifest.fingerprint()
        started = time.monotonic()
        triggered = False
        while True:
            run = self.status.get(dataset_id)
            current = run is not None and run.get("input_fingerprint") == fingerprint
            if current and run.get("status") in {SUCCEEDED, REJECTED}:
                return str(run["status"]), [str(e) for e in run.get("errors") or []]
            elapsed = time.monotonic() - started
            waiting_for_event = manifest_written and elapsed < self.s.etl_wait_s / 2
            if not triggered and not waiting_for_event and not (current and run.get("status") == "IN_PROGRESS"):
                self.invoke_etl(manifest_key)
                triggered = True
            if elapsed > self.s.etl_wait_s:
                return str((run or {}).get("status", "TIMEOUT")), [f"no ETL result within {self.s.etl_wait_s:.0f} s"]
            self.sleep(self.s.etl_poll_s)

    def _sessions(self, season: int, event: EventInfo, ctx: RaceContext, warnings: list[str]) -> list[str]:
        rows: list[dict[str, Any]] = []
        sessions = ["Q"] + (["S"] if event.has_sprint else [])
        for code in sessions:
            content = self._with_attempts(f"session {code}", lambda c=code: self.source.session_results(season, event, c))
            if content is None:
                warnings.append(f"{code}: results not available from the source")
                continue
            self.lake.put(lake.raw_key(season, event.race_id, f"session_{code}_results.csv"), content)
            parsed, errors = session_results_rows(content, season, event.round, event.race_id, code)
            if errors:
                warnings.extend(errors[:3])
                continue  # documented, not published: never publish a classification that failed validation
            rows.extend(parsed)
        if rows:
            errors = check_unique(rows, ("season", "round", "race_id", "session", "driver"), "session_results")
            if errors:
                warnings.extend(errors)
                return []
            self.lake.put(lake.curated_key(season, "session_results", event.race_id),
                          lake.rows_to_csv(rows, SESSION_RESULTS_SCHEMA))
        return sorted({row["session"] for row in rows})

    def _telemetry(self, season: int, event: EventInfo, ctx: RaceContext, extract, workdir: Path,
                   warnings: list[str]) -> dict[str, Any]:
        from etl.telemetry import build_driving_style, fastest_laps, lap_trace

        results = list(csv.DictReader(io.StringIO(extract.files["results.csv"].decode("utf-8"))))
        known = {row["Abbreviation"] for row in results}
        try:
            style = build_driving_style(extract.telemetry_dir, ctx, known)
            self.lake.put(lake.curated_key(season, "driving_style", event.race_id),
                          lake.rows_to_csv(style, DRIVING_STYLE_SCHEMA))
        except DataValidationError as exc:
            warnings.append(f"driving style not published: {exc} {exc.errors[:2]}")
            style = []
        laps_csv = workdir / "laps.csv"
        laps_csv.write_bytes(extract.files["laps.csv"])
        published: dict[str, list[int]] = {}
        for driver, lap in fastest_laps(laps_csv).items():
            telemetry_csv = extract.telemetry_dir / f"{driver}.csv"
            if not telemetry_csv.is_file():
                continue
            trace = lap_trace(laps_csv, telemetry_csv, event.race_id, driver, lap, TRACE_POINTS)
            if trace is None:
                continue
            self.lake.put(lake.telemetry_lap_key(season, event.race_id, driver, lap),
                          json.dumps(trace, separators=(",", ":")).encode(), "application/json")
            published[driver] = [lap]
        self.lake.put(lake.telemetry_index_key(season, event.race_id), json.dumps(
            {"drivers": published, "selection": "fastest representative lap per driver",
             "max_points": TRACE_POINTS}, sort_keys=True).encode(), "application/json")
        return {"driving_style_drivers": len(style), "lap_traces": len(published)}

    # ------------------------------------------------------------------ finalize
    def finalize(self, job_id: str) -> str:
        job = self.jobs.get_job(job_id)
        if job is None or job.get("status") not in {"QUEUED", "RUNNING"}:
            return "ignored_inactive"
        if not self.jobs.claim_finalization(job_id):
            return "already_finalizing"
        succeeded, failed = int(job.get("races_succeeded", 0)), int(job.get("races_failed", 0))
        race_errors = [f"{race_id}: {race.get('error')}" for race_id, race in sorted((job.get("races") or {}).items())
                       if race.get("status") in RACE_DONE_BAD and race.get("error")]
        outcome = job_outcome(succeeded, failed)
        if succeeded == 0:
            self.jobs.complete_job(job_id, FAILED, errors=race_errors or ["no race succeeded"])
            return FAILED
        try:
            result = self.finalizer(job)
        except Exception as exc:  # noqa: BLE001 - races are intact; only the publish step failed
            logger.exception("finalization failed", extra={"job_id": job_id})
            self.jobs.complete_job(job_id, FAILED, errors=[*race_errors, f"finalization failed: {exc}"[:500]])
            return FAILED
        validation = result.get("validation")
        if validation and validation.get("failures"):
            race_errors.append(f"season validation: {validation['failures']} failed check(s)")
        self.jobs.complete_job(job_id, outcome, validation=_compact(validation), errors=race_errors,
                               published=bool(result.get("published")))
        logger.info("job finalized", extra={"job_id": job_id, "outcome": outcome})
        return outcome


def _compact(validation: dict[str, Any] | None) -> dict[str, Any] | None:
    """What fits the job item: counts plus each check's status/detail (no bulky data)."""
    if not validation:
        return None
    return {key: validation.get(key) for key in ("season", "passed", "warnings", "failures", "ok")} | {
        "checks": [{"name": c["name"], "status": c["status"], "detail": c["detail"][:300]}
                   for c in validation.get("checks", [])]}
