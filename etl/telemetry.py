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


# --- Distance-aligned lap traces --------------------------------------------------
# One lap is sliced from a driver's telemetry by the lap's session-time window
# (LapStartTime .. Time in the raw laps.csv) and downsampled with a fixed stride.
# Shared by the local APEX API, the 2025 publisher and the cloud season worker.
TRACE_COLUMNS = ("distance_m", "time_s", "speed_kph", "throttle_pct", "brake", "gear", "rpm", "drs_open")

_TRACE_SQL = """
WITH lap AS (
    SELECT CAST(LapStartTime AS INTERVAL) AS lap_start, CAST("Time" AS INTERVAL) AS lap_end
    FROM read_csv($laps, all_varchar = true)
    WHERE Driver = $driver AND TRY_CAST(LapNumber AS DOUBLE) = $lap
),
samples AS (
    SELECT CAST(t.SessionTime AS INTERVAL) AS st, t.Distance, t.Speed, t.Throttle, t.Brake, t.nGear, t.RPM, t.DRS
    FROM read_csv($telemetry, header = true,
                  types = {'SessionTime': 'VARCHAR', 'Distance': 'DOUBLE', 'Speed': 'DOUBLE', 'Throttle': 'DOUBLE',
                           'Brake': 'BOOLEAN', 'nGear': 'INTEGER', 'RPM': 'DOUBLE', 'DRS': 'INTEGER'}) AS t, lap
    WHERE CAST(t.SessionTime AS INTERVAL) >= lap.lap_start AND CAST(t.SessionTime AS INTERVAL) < lap.lap_end
),
numbered AS (
    SELECT *, ROW_NUMBER() OVER (ORDER BY st) - 1 AS i, COUNT(*) OVER () AS n,
           MIN(Distance) OVER () AS d0, MIN(st) OVER () AS t0
    FROM samples
)
SELECT ROUND(Distance - d0, 1) AS distance_m,
       ROUND(EPOCH(st - t0), 3) AS time_s,
       Speed AS speed_kph, Throttle AS throttle_pct, CASE WHEN Brake THEN 1 ELSE 0 END AS brake,
       nGear AS gear, RPM AS rpm, CASE WHEN DRS IN (10, 12, 14) THEN 1 ELSE 0 END AS drs_open, n
FROM numbered
WHERE n <= $max_points OR i % CAST(CEIL(n / $max_points) AS BIGINT) = 0
ORDER BY st
"""

_LAP_META_SQL = """
SELECT LapTime, Compound, TyreLife FROM read_csv($laps, all_varchar = true)
WHERE Driver = $driver AND TRY_CAST(LapNumber AS DOUBLE) = $lap
"""

# Representative laps: fastest timed lap that is not lap 1, not an in/out lap and not deleted.
_FASTEST_SQL = """
SELECT Driver AS driver, CAST(ARG_MIN(TRY_CAST(LapNumber AS DOUBLE), CAST(LapTime AS INTERVAL)) AS INTEGER) AS lap
FROM read_csv($laps, all_varchar = true)
WHERE COALESCE(LapTime, '') NOT IN ('', 'NaT', 'nan')
  AND TRY_CAST(LapNumber AS DOUBLE) > 1
  AND COALESCE(PitInTime, '') IN ('', 'NaT', 'nan') AND COALESCE(PitOutTime, '') IN ('', 'NaT', 'nan')
  AND LOWER(COALESCE(Deleted, 'false')) <> 'true'
GROUP BY Driver ORDER BY Driver
"""


def _connect_bounded() -> "duckdb.DuckDBPyConnection":
    con = duckdb.connect(database=":memory:")
    con.execute("SET memory_limit = '1GB'")
    return con


def fastest_laps(laps_csv: Path) -> dict[str, int]:
    """Driver -> lap number of their fastest representative lap, from a raw laps.csv."""
    con = _connect_bounded()
    try:
        rows = con.execute(_FASTEST_SQL, {"laps": Path(laps_csv).as_posix()}).fetchall()
    finally:
        con.close()
    return {driver: int(lap) for driver, lap in rows if lap is not None}


def lap_trace(laps_csv: Path, telemetry_csv: Path, race_id: str, driver: str, lap: int,
              max_points: int) -> dict[str, Any] | None:
    """Downsampled, distance-aligned trace for one lap, or None when the lap has no samples."""
    from etl.parsing import parse_duration, parse_int, parse_string

    params = {"laps": Path(laps_csv).as_posix(), "driver": driver, "lap": float(lap)}
    con = _connect_bounded()
    try:
        rows = con.execute(_TRACE_SQL, {**params, "telemetry": Path(telemetry_csv).as_posix(),
                                        "max_points": max_points}).fetchall()
        meta = con.execute(_LAP_META_SQL, params).fetchone()
    finally:
        con.close()
    if not rows:
        return None
    trace = {name: [row[i] for row in rows] for i, name in enumerate(TRACE_COLUMNS)}
    return {
        "race_id": race_id, "driver": driver, "lap": lap,
        "lap_time_s": parse_duration(meta[0]) if meta else None,
        "compound": parse_string(meta[1]) if meta else None,
        "tyre_life": parse_int(meta[2]) if meta else None,
        "samples_total": rows[0][-1], "samples_returned": len(rows),
        "lap_distance_m": trace["distance_m"][-1], "max_speed_kph": max(trace["speed_kph"]),
        "trace": trace,
    }
