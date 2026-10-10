"""Driving-style metrics from high-frequency car telemetry (local processing only).

Why local, not Lambda: one race of telemetry is ~165 MB (5.7 GB per season) of
~4-7 Hz samples. Uploading it would multiply the credit-funded S3 footprint
~500x, and processing it in Lambda would need far more memory/time than the
small race files. DuckDB streams the CSVs from disk with bounded memory, and only
the small curated result (~2 KB per race) is published to the data lake.

This module imports duckdb and is therefore excluded from the Lambda package
(see scripts/package_lambda.py).
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any

import duckdb

from etl.schemas import DRIVING_STYLE_SCHEMA
from etl.transform import RaceContext
from etl.validation import DataValidationError, check_unique

logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = ("Time", "RPM", "Speed", "nGear", "Throttle", "Brake", "DRS", "Distance")
MAX_FILE_BYTES = 60 * 1024 * 1024
FULL_THROTTLE_PCT = 98
COASTING_THROTTLE_PCT = 5
# FastF1 DRS codes 10/12/14 mean the flap is open (8 = eligible, 0/1 = closed).
DRS_OPEN_CODES = (10, 12, 14)

_SQL = f"""
WITH samples AS (
    SELECT
        regexp_extract(filename, '([A-Z]{{3}})\\.csv$', 1) AS driver,
        CAST("Time" AS INTERVAL) AS t,
        Speed, Throttle, Brake, nGear, RPM, DRS, Distance
    FROM read_csv($files, header = true, filename = true,
                  types = {{'Time': 'VARCHAR', 'RPM': 'DOUBLE', 'Speed': 'DOUBLE', 'nGear': 'INTEGER',
                           'Throttle': 'DOUBLE', 'Brake': 'BOOLEAN', 'DRS': 'INTEGER',
                           'Distance': 'DOUBLE'}})
),
moving AS (
    -- Stationary samples (grid, pit box) would inflate coasting/throttle ratios.
    SELECT *, nGear <> LAG(nGear) OVER (PARTITION BY driver ORDER BY t) AS gear_changed
    FROM samples
    WHERE Speed > 0
)
SELECT
    driver,
    COUNT(*) AS samples,
    MAX(Speed) AS max_speed_kph,
    AVG(Speed) AS avg_speed_kph,
    AVG(CASE WHEN Throttle >= {FULL_THROTTLE_PCT} THEN 1 ELSE 0 END) AS full_throttle_ratio,
    AVG(CASE WHEN Brake THEN 1 ELSE 0 END) AS braking_ratio,
    AVG(CASE WHEN Throttle < {COASTING_THROTTLE_PCT} AND NOT Brake THEN 1 ELSE 0 END) AS coasting_ratio,
    AVG(CASE WHEN DRS IN {DRS_OPEN_CODES} THEN 1 ELSE 0 END) AS drs_open_ratio,
    AVG(RPM) AS avg_rpm,
    COUNT(*) FILTER (WHERE gear_changed) / NULLIF((MAX(Distance) - MIN(Distance)) / 1000.0, 0)
        AS gear_changes_per_km
FROM moving
GROUP BY driver
ORDER BY driver
"""


def _check_files(files: list[Path]) -> list[str]:
    errors = []
    for path in files:
        if path.stat().st_size > MAX_FILE_BYTES:
            errors.append(f"{path.name}: {path.stat().st_size} bytes exceeds {MAX_FILE_BYTES}")
            continue
        with path.open(encoding="utf-8", newline="") as handle:
            header = next(csv.reader(handle), [])
        missing = [column for column in REQUIRED_COLUMNS if column not in header]
        if missing:
            errors.append(f"{path.name}: missing columns {missing}")
    return errors


def build_driving_style(telemetry_dir: Path, ctx: RaceContext, known_drivers: set[str]) -> list[dict[str, Any]]:
    """Aggregate every <DRIVER>.csv in telemetry_dir into one row per driver."""
    files = sorted(telemetry_dir.glob("*.csv"))
    if not files:
        raise DataValidationError(f"no telemetry files in {telemetry_dir}")
    errors = _check_files(files)
    if errors:
        raise DataValidationError("telemetry failed validation", errors)

    con = duckdb.connect(database=":memory:")
    con.execute("SET memory_limit = '1GB'")  # bounded memory regardless of input size
    cursor = con.execute(_SQL, {"files": [path.as_posix() for path in files]})
    names = [description[0] for description in cursor.description]
    rows = []
    for values in cursor.fetchall():
        record = dict(zip(names, values))
        rows.append({
            **ctx.key(),
            "driver": record["driver"],
            "samples": record["samples"],
            "max_speed_kph": round(record["max_speed_kph"], 1),
            "avg_speed_kph": round(record["avg_speed_kph"], 2),
            "full_throttle_ratio": round(record["full_throttle_ratio"], 4),
            "braking_ratio": round(record["braking_ratio"], 4),
            "coasting_ratio": round(record["coasting_ratio"], 4),
            "drs_open_ratio": round(record["drs_open_ratio"], 4),
            "avg_rpm": round(record["avg_rpm"], 0),
            "gear_changes_per_km": None if record["gear_changes_per_km"] is None
            else round(record["gear_changes_per_km"], 3),
        })

    errors = check_unique(rows, ("driver",), "driving_style")
    unknown = sorted({row["driver"] for row in rows} - known_drivers)
    if unknown:
        errors.append(f"telemetry drivers {unknown} not in race results (referential integrity)")
    for row in rows:
        ratios = [row[k] for k in ("full_throttle_ratio", "braking_ratio", "coasting_ratio", "drs_open_ratio")]
        if any(not 0 <= value <= 1 for value in ratios):
            errors.append(f"{row['driver']}: ratio outside [0, 1]")
        if not 0 < row["max_speed_kph"] < 400:
            errors.append(f"{row['driver']}: implausible max speed {row['max_speed_kph']}")
    if errors:
        raise DataValidationError("driving-style output failed validation", errors)
    if tuple(rows[0]) != DRIVING_STYLE_SCHEMA:
        raise RuntimeError("driving_style builder is out of sync with its schema")
    return rows
