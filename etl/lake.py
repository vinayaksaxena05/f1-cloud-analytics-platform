"""Data-lake layout, manifests and deterministic CSV serialisation.

Layout (all keys are deterministic, ASCII and derived from season + race id):

    raw/{season}/{race_id}/{laps,results,weather}.csv     immutable inputs
    raw/{season}/{race_id}/_manifest.json                 commit marker -> triggers ETL
    processed/{season}/{race_id}/laps_clean.csv           conformed, typed lap data
    processed/{season}/{race_id}/_SUCCESS.json            run record (status recovery)
    processed/{season}/_rejections/{race_id}/{fp}.json    why an input was rejected
    curated/{season}/{dataset}/race_id={race_id}/data.csv analytics-ready, hive-partitioned

Added for multi-season processing (written by the season worker, never by the ETL):

    raw/{season}/{race_id}/_provenance.json               extraction provenance (no trigger)
    processed/{season}/_calendar.csv                      season calendar used for the job
    processed/{season}/_season_validation.json            cross-race validation report
    curated/{season}/telemetry_laps/race_id={race_id}/    published lap traces (JSON)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from etl.schemas import RAW_CONTRACTS

# Bump when transformation logic changes in a way that should reprocess
# existing inputs. It is part of every dataset fingerprint.
TRANSFORM_VERSION = "1"
MANIFEST_NAME = "_manifest.json"
MANIFEST_FIELDS = ("season", "race_id", "round", "event_date", "files")
_RACE_ID = re.compile(r"^[a-z0-9_]{2,40}$")


def slugify_race(name: str) -> str:
    """'são_paulo' -> 'sao_paulo'. Keys stay ASCII for S3 events, DuckDB and Windows."""
    ascii_text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")
    if not _RACE_ID.match(slug):
        raise ValueError(f"cannot derive a valid race id from {name!r}")
    return slug


def raw_key(season: int, race_id: str, file_name: str) -> str:
    return f"raw/{season}/{race_id}/{file_name}"


def manifest_key(season: int, race_id: str) -> str:
    return raw_key(season, race_id, MANIFEST_NAME)


def processed_laps_key(season: int, race_id: str) -> str:
    return f"processed/{season}/{race_id}/laps_clean.csv"


def success_marker_key(season: int, race_id: str) -> str:
    return f"processed/{season}/{race_id}/_SUCCESS.json"


def rejection_key(season: int, race_id: str, fingerprint: str) -> str:
    return f"processed/{season}/_rejections/{race_id}/{fingerprint[:16]}.json"


def curated_key(season: int, dataset: str, race_id: str) -> str:
    return f"curated/{season}/{dataset}/race_id={race_id}/data.csv"


def telemetry_lap_key(season: int, race_id: str, driver: str, lap: int) -> str:
    return f"curated/{season}/telemetry_laps/race_id={race_id}/{driver}_{lap}.json"


def telemetry_index_key(season: int, race_id: str) -> str:
    return f"curated/{season}/telemetry_laps/race_id={race_id}/_index.json"


def calendar_key(season: int) -> str:
    return f"processed/{season}/_calendar.csv"


def provenance_key(season: int, race_id: str) -> str:
    # Not a manifest, so writing it never triggers the ETL.
    return f"raw/{season}/{race_id}/_provenance.json"


def season_validation_key(season: int) -> str:
    return f"processed/{season}/_season_validation.json"


def parse_manifest_key(key: str) -> tuple[int, str] | None:
    """Return (season, race_id) if key is a raw manifest, else None (recursion guard)."""
    match = re.fullmatch(r"raw/(\d{4})/([a-z0-9_]+)/" + re.escape(MANIFEST_NAME), key)
    return (int(match[1]), match[2]) if match else None


@dataclass(frozen=True)
class Manifest:
    season: int
    race_id: str
    round: int
    event_date: str
    files: dict[str, dict[str, Any]]  # file name -> {"sha256", "bytes", "rows"}
    source: dict[str, Any]

    @property
    def dataset_id(self) -> str:
        return f"{self.season}/{self.race_id}"

    def fingerprint(self) -> str:
        """Identity of the input content + transform logic (not upload time)."""
        parts = [TRANSFORM_VERSION, str(self.season), self.race_id, str(self.round)]
        parts += [f"{name}:{self.files[name]['sha256']}" for name in sorted(self.files)]
        return hashlib.sha256("|".join(parts).encode()).hexdigest()

    def to_json(self) -> bytes:
        body = {
            "season": self.season, "race_id": self.race_id, "round": self.round,
            "event_date": self.event_date, "files": self.files, "source": self.source,
        }
        return json.dumps(body, indent=2, sort_keys=True).encode("utf-8")

    @classmethod
    def from_json(cls, data: bytes) -> "Manifest":
        body = json.loads(data)
        missing = [name for name in MANIFEST_FIELDS if name not in body]
        if missing:
            raise ValueError(f"manifest missing fields {missing}")
        unknown = set(body["files"]) - set(RAW_CONTRACTS)
        absent = set(RAW_CONTRACTS) - set(body["files"])
        if unknown or absent:
            raise ValueError(f"manifest files mismatch: unknown={sorted(unknown)} absent={sorted(absent)}")
        if not _RACE_ID.match(body["race_id"]):
            raise ValueError(f"invalid race_id {body['race_id']!r}")
        return cls(
            season=int(body["season"]), race_id=body["race_id"], round=int(body["round"]),
            event_date=str(body["event_date"]), files=body["files"], source=body.get("source", {}),
        )


def _format(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def rows_to_csv(rows: list[dict[str, Any]], columns: tuple[str, ...]) -> bytes:
    """Deterministic CSV: fixed column order, LF line endings, explicit null = empty."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_format(row.get(column)) for column in columns])
    return buffer.getvalue().encode("utf-8")
