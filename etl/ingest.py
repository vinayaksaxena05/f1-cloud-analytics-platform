"""Ingestion: validate local F1 race folders and publish them to the raw zone.

Source layout (as produced by the reference project's FastF1 extraction):

    <source>/<season>/<race_folder>/{laps,results,weather}.csv

Race calendar metadata (round, date) comes from a races CSV with the reference
``dim_races.csv`` columns ``RoundNumber,Race,EventDate``.

Order of operations per race (the manifest is the commit marker):
 1. validate every file locally (same contracts as the ETL) -> reject early
 2. upload the CSVs (skipped when byte-identical: idempotent, no new versions)
 3. upload ``_manifest.json`` last; its creation triggers the ETL Lambda
Telemetry is deliberately *not* ingested (see docs/architecture.md).
"""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from pathlib import Path

from etl import lake
from etl.schemas import RAW_CONTRACTS
from etl.storage import Storage, sha256_hex
from etl.validation import validate_raw_file

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RaceCalendarEntry:
    round: int
    source_folder: str
    event_date: str


@dataclass
class IngestResult:
    race_id: str
    status: str  # uploaded | unchanged | rejected | missing
    uploaded: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def load_calendar(races_csv: Path) -> dict[str, RaceCalendarEntry]:
    """Map race_id -> calendar entry from a dim_races-style CSV."""
    calendar: dict[str, RaceCalendarEntry] = {}
    with races_csv.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            race_id = lake.slugify_race(row["Race"])
            calendar[race_id] = RaceCalendarEntry(
                round=int(row["RoundNumber"]),
                source_folder=row["Race"],
                event_date=row["EventDate"][:10],
            )
    return calendar


def ingest_race(
    storage: Storage,
    season_dir: Path,
    season: int,
    entry: RaceCalendarEntry,
    max_raw_bytes: int,
) -> IngestResult:
    folder = season_dir / entry.source_folder
    contents: dict[str, bytes] = {}
    missing: list[str] = []
    for name in RAW_CONTRACTS:
        path = folder / name
        if path.is_file():
            contents[name] = path.read_bytes()
        else:
            missing.append(f"{name}: not found in {folder}")
    return publish_raw(storage, season, lake.slugify_race(entry.source_folder), entry.round, entry.event_date,
                       contents, {"folder": entry.source_folder, "tool": "etl.ingest"}, max_raw_bytes, missing)


def publish_raw(
    storage: Storage,
    season: int,
    race_id: str,
    round_number: int,
    event_date: str,
    files: dict[str, bytes],
    source: dict,
    max_raw_bytes: int,
    known_errors: list[str] | None = None,
) -> IngestResult:
    """Validate raw race files in memory and publish them, manifest last.

    Shared by the local ingest script and the cloud season worker, so both apply
    the same contracts and the same idempotent, content-addressed writes.
    ``source`` must be deterministic: it is part of the manifest bytes, and an
    unchanged manifest is not rewritten (so it does not re-trigger the ETL).
    """
    result = IngestResult(race_id=race_id, status="uploaded", errors=list(known_errors or []))
    contents: dict[str, bytes] = {}
    files_meta: dict[str, dict] = {}
    for name, contract in RAW_CONTRACTS.items():
        data = files.get(name)
        if data is None:
            if not known_errors:
                result.errors.append(f"{name}: not provided")
            continue
        report, _ = validate_raw_file(contract, data, max_raw_bytes)
        if not report.ok:
            result.errors.extend(f"{name}: {error}" for error in report.errors)
            continue
        contents[name] = data
        files_meta[name] = {"sha256": sha256_hex(data), "bytes": len(data), "rows": report.row_count}

    if result.errors:
        result.status = "missing" if not contents else "rejected"
        logger.error("race not ingested", extra={"race_id": race_id, "errors": result.errors})
        return result

    for name, data in contents.items():
        key = lake.raw_key(season, race_id, name)
        if storage.put(key, data):
            result.uploaded.append(key)

    manifest = lake.Manifest(
        season=season, race_id=race_id, round=round_number, event_date=event_date,
        files=files_meta, source=source,
    )
    if storage.put(lake.manifest_key(season, race_id), manifest.to_json(), "application/json"):
        result.uploaded.append(lake.manifest_key(season, race_id))
    if not result.uploaded:
        result.status = "unchanged"
    logger.info("race ingested", extra={"race_id": race_id, "status": result.status,
                                        "uploaded": len(result.uploaded)})
    return result
