"""Race ETL orchestration: manifest -> validate -> transform -> validate -> publish.

``process_race`` is the single entry point used by the Lambda handler, the local
runner and the tests. It never raises for bad *data* (that is recorded as
REJECTED and reported); it re-raises unexpected/transient errors after recording
FAILED so the caller (Lambda async retry + DLQ) can retry.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from etl import lake
from etl.observability import emit_metrics
from etl.schemas import CURATED_SCHEMAS, LAPS_CONTRACT, RAW_CONTRACTS, RESULTS_CONTRACT
from etl.status import FAILED, REJECTED, SUCCEEDED, RunOwnershipLost, StatusStore, utc_now_iso
from etl.storage import ObjectNotFound, Storage, sha256_hex
from etl.transform import PROCESSED_LAPS_COLUMNS, RaceContext, transform_race
from etl.validation import DataValidationError, check_unique, validate_curated, validate_raw_file

logger = logging.getLogger(__name__)


@dataclass
class RunOutcome:
    dataset_id: str
    status: str            # SUCCEEDED | REJECTED | SKIPPED
    reason: str = ""
    run_id: str = ""
    outputs: list[str] = field(default_factory=list)
    written: int = 0       # outputs whose content actually changed
    errors: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class PipelineSettings:
    max_raw_bytes: int = 20 * 1024 * 1024
    lease_s: int = 120  # > Lambda timeout so a live run is never stolen


def _load_inputs(storage: Storage, manifest: lake.Manifest, settings: PipelineSettings):
    """Fetch, integrity-check and validate the three raw files."""
    typed: dict[str, list[dict[str, Any]]] = {}
    reports = []
    errors: list[str] = []
    for name, contract in RAW_CONTRACTS.items():
        key = lake.raw_key(manifest.season, manifest.race_id, name)
        try:
            content = storage.get(key)
        except ObjectNotFound:
            errors.append(f"{name}: listed in manifest but not found at {key}")
            continue
        expected = manifest.files[name]["sha256"]
        if sha256_hex(content) != expected:
            errors.append(f"{name}: checksum mismatch with manifest (file changed after manifest)")
            continue
        report, rows = validate_raw_file(contract, content, settings.max_raw_bytes)
        reports.append(report.as_dict())
        errors.extend(f"{name}: {error}" for error in report.errors)
        typed[name] = rows

    if not errors:
        errors += check_unique(typed[LAPS_CONTRACT.name], ("Driver", "LapNumber"), "laps.csv")
        errors += check_unique(typed[RESULTS_CONTRACT.name], ("DriverNumber",), "results.csv")
        # Referential integrity: every driver with laps must appear in the results.
        known = {row["Abbreviation"] for row in typed[RESULTS_CONTRACT.name]}
        orphans = sorted({row["Driver"] for row in typed[LAPS_CONTRACT.name]} - known)
        if orphans:
            errors.append(f"laps.csv: drivers {orphans} have laps but no result row")
    return typed, reports, errors


def process_race(
    storage: Storage,
    status_store: StatusStore,
    manifest_key: str,
    settings: PipelineSettings = PipelineSettings(),
    run_id: str | None = None,
) -> RunOutcome:
    started = time.monotonic()
    run_id = run_id or uuid.uuid4().hex

    try:
        manifest = lake.Manifest.from_json(storage.get(manifest_key))
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        # Cannot even identify the dataset: report and stop (nothing to retry).
        logger.error("invalid manifest", extra={"manifest_key": manifest_key, "error": str(exc)})
        emit_metrics({"DatasetsRejected": 1}, {"manifest_key": manifest_key})
        return RunOutcome(dataset_id=manifest_key, status=REJECTED, reason="invalid_manifest",
                          run_id=run_id, errors=[str(exc)])

    dataset_id = manifest.dataset_id
    fingerprint = manifest.fingerprint()
    log = {"dataset_id": dataset_id, "run_id": run_id, "fingerprint": fingerprint[:16]}

    claim = status_store.claim(dataset_id, fingerprint, run_id, settings.lease_s)
    if not claim.claimed:
        logger.info("skipping dataset", extra={**log, "reason": claim.reason})
        emit_metrics({"DatasetsSkipped": 1}, {**log, "reason": claim.reason})
        return RunOutcome(dataset_id=dataset_id, status="SKIPPED", reason=claim.reason, run_id=run_id)
    logger.info("claimed dataset", extra={**log, "reason": claim.reason})

    rows_in = 0
    try:
        typed, reports, errors = _load_inputs(storage, manifest, settings)
        rows_in = sum(report["rows"] for report in reports)
        if errors:
            raise DataValidationError("raw input failed validation", errors)

        ctx = RaceContext(season=manifest.season, round=manifest.round, race_id=manifest.race_id)
        result = transform_race(
            typed["laps.csv"], typed["results.csv"], typed["weather.csv"], ctx
        )
        output_errors = [
            error for dataset, rows in result.curated.items() for error in validate_curated(dataset, rows)
        ]
        if not result.curated["race_results"] or not result.curated["driver_race_pace"]:
            output_errors.append("transform produced no results or no pace rows")
        if output_errors:
            raise DataValidationError("curated output failed validation", output_errors)

        # Publish only if we still own the dataset (a newer input may have arrived).
        status_store.assert_owner(dataset_id, run_id)
        objects = {
            lake.processed_laps_key(ctx.season, ctx.race_id):
                lake.rows_to_csv(result.processed_laps, PROCESSED_LAPS_COLUMNS),
            **{
                lake.curated_key(ctx.season, dataset, ctx.race_id):
                    lake.rows_to_csv(rows, CURATED_SCHEMAS[dataset])
                for dataset, rows in sorted(result.curated.items())
            },
        }
        written = sum(storage.put(key, body) for key, body in objects.items())
        outputs = sorted(objects)

        stats = {
            **result.stats,
            "rows_in": rows_in,
            **{f"rows_{dataset}": len(rows) for dataset, rows in result.curated.items()},
        }
        quality_warnings = [f"{r['file']}: {w}" for r in reports for w in r["warnings"]]
        marker = {
            "dataset_id": dataset_id, "input_fingerprint": fingerprint, "run_id": run_id,
            "transform_version": lake.TRANSFORM_VERSION, "outputs": outputs, "stats": stats,
            "quality_warnings": quality_warnings, "completed_at": utc_now_iso(),
        }
        storage.put(lake.success_marker_key(ctx.season, ctx.race_id),
                    json.dumps(marker, indent=2, sort_keys=True).encode(), "application/json")

        duration_ms = int((time.monotonic() - started) * 1000)
        status_store.complete(dataset_id, run_id, SUCCEEDED, {
            "outputs": outputs, "rows_in": rows_in, "rows_rejected": 0, "duration_ms": duration_ms,
            "objects_written": written, "stats": stats, "quality_warnings": quality_warnings[:10],
        })
        if quality_warnings:
            logger.warning("dataset has data-quality warnings", extra={**log, "warnings": quality_warnings})
        emit_metrics({"DatasetsSucceeded": 1, "RowsIn": rows_in, "RowsRejected": 0,
                      "DurationMs": duration_ms}, log)
        logger.info("dataset succeeded", extra={**log, "objects_written": written, "stats": stats})
        return RunOutcome(dataset_id, SUCCEEDED, claim.reason, run_id, outputs, written, [], stats)

    except DataValidationError as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        report = {
            "dataset_id": dataset_id, "input_fingerprint": fingerprint, "run_id": run_id,
            "message": str(exc), "errors": exc.errors, "rejected_at": utc_now_iso(),
        }
        storage.put(lake.rejection_key(manifest.season, manifest.race_id, fingerprint),
                    json.dumps(report, indent=2).encode(), "application/json")
        status_store.complete(dataset_id, run_id, REJECTED, {
            "errors": exc.errors, "duration_ms": duration_ms, "rows_in": rows_in,
            "rows_rejected": rows_in,
        })
        emit_metrics({"DatasetsRejected": 1, "RowsIn": rows_in, "RowsRejected": rows_in,
                      "DurationMs": duration_ms}, log)
        logger.error("dataset rejected", extra={**log, "errors": exc.errors[:5]})
        return RunOutcome(dataset_id, REJECTED, str(exc), run_id, errors=exc.errors)

    except RunOwnershipLost:
        logger.warning("run superseded by newer input; outputs not published", extra=log)
        return RunOutcome(dataset_id, "SKIPPED", "superseded", run_id)

    except Exception as exc:
        try:
            status_store.complete(dataset_id, run_id, FAILED, {
                "errors": [repr(exc)], "duration_ms": int((time.monotonic() - started) * 1000),
            })
        except Exception:  # status write failure must not mask the original error
            logger.exception("could not record FAILED status", extra=log)
        logger.exception("dataset failed", extra=log)
        raise
