"""Explicit data contracts for raw inputs and curated outputs.

Raw contracts describe the FastF1-derived CSVs produced by the reference project
(`formula1-data-analysis/data/raw/<season>/<race>/`). Curated schemas are the
public contract consumed by the DuckDB query layer and the dashboard; changing a
column here is a breaking change and must be reflected in ``app/sql``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ColumnType(str, Enum):
    STRING = "string"
    INTEGER = "integer"      # FastF1 writes integers as floats ("1.0"); both accepted
    FLOAT = "float"
    BOOLEAN = "boolean"      # "True" / "False"
    DURATION = "duration"    # pandas timedelta text, e.g. "0 days 00:01:31.677000"
    TIMESTAMP = "timestamp"  # ISO-like "2025-12-07 13:03:27.585"


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    type: ColumnType
    nullable: bool = True
    # Maximum tolerated share of null values (0..1). Exceeding it rejects the file.
    max_null_ratio: float = 1.0


@dataclass(frozen=True)
class RawFileContract:
    name: str            # file name inside the race folder
    columns: tuple[ColumnSpec, ...]
    min_rows: int
    max_rows: int

    @property
    def required_columns(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)


C = ColumnSpec
T = ColumnType

LAPS_CONTRACT = RawFileContract(
    name="laps.csv",
    columns=(
        C("Driver", T.STRING, nullable=False, max_null_ratio=0.0),
        C("DriverNumber", T.INTEGER, nullable=False, max_null_ratio=0.0),
        C("Team", T.STRING, max_null_ratio=0.05),
        C("LapNumber", T.INTEGER, nullable=False, max_null_ratio=0.0),
        # A few laps per race legitimately have no time (crashes, red flags).
        C("LapTime", T.DURATION, max_null_ratio=0.25),
        # Tyre data is sometimes missing upstream for whole stints (2025 Miami,
        # laps 1-24). Lap times are still valid, so tolerate up to 50% and report it.
        C("Stint", T.INTEGER, max_null_ratio=0.5),
        C("Compound", T.STRING, max_null_ratio=0.5),
        C("TyreLife", T.INTEGER, max_null_ratio=0.5),
        C("FreshTyre", T.BOOLEAN),
        C("PitInTime", T.DURATION),
        C("PitOutTime", T.DURATION),
        C("Sector1Time", T.DURATION),
        C("Sector2Time", T.DURATION),
        C("Sector3Time", T.DURATION),
        C("TrackStatus", T.STRING),
        C("Position", T.INTEGER),
        C("Deleted", T.BOOLEAN),
        C("IsAccurate", T.BOOLEAN),
    ),
    min_rows=20,
    max_rows=5_000,
)

RESULTS_CONTRACT = RawFileContract(
    name="results.csv",
    columns=(
        C("DriverNumber", T.INTEGER, nullable=False, max_null_ratio=0.0),
        C("Abbreviation", T.STRING, nullable=False, max_null_ratio=0.0),
        C("FullName", T.STRING, max_null_ratio=0.0),
        C("TeamName", T.STRING, nullable=False, max_null_ratio=0.0),
        C("Position", T.INTEGER, max_null_ratio=0.2),
        C("ClassifiedPosition", T.STRING),
        C("GridPosition", T.INTEGER),
        C("Status", T.STRING),
        C("Points", T.FLOAT, nullable=False, max_null_ratio=0.0),
        C("Laps", T.INTEGER),
    ),
    min_rows=10,
    max_rows=30,
)

WEATHER_CONTRACT = RawFileContract(
    name="weather.csv",
    columns=(
        C("Time", T.DURATION, nullable=False, max_null_ratio=0.0),
        C("AirTemp", T.FLOAT, max_null_ratio=0.1),
        C("TrackTemp", T.FLOAT, max_null_ratio=0.1),
        C("Humidity", T.FLOAT, max_null_ratio=0.1),
        C("Rainfall", T.BOOLEAN),
        C("WindSpeed", T.FLOAT),
    ),
    min_rows=1,
    max_rows=2_000,
)

RAW_CONTRACTS: dict[str, RawFileContract] = {
    contract.name: contract for contract in (LAPS_CONTRACT, RESULTS_CONTRACT, WEATHER_CONTRACT)
}

# Allowed tyre compounds. Anything else (FastF1 writes "nan"/"None" strings for
# unknown compounds) is normalised to UNKNOWN and counted, not silently dropped.
KNOWN_COMPOUNDS = frozenset({"SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET"})
UNKNOWN_COMPOUND = "UNKNOWN"

# --- Curated output schemas (column order is the file column order) -----------

RACE_KEY = ("season", "round", "race_id")

CURATED_SCHEMAS: dict[str, tuple[str, ...]] = {
    "race_results": RACE_KEY + (
        "driver", "driver_number", "full_name", "team", "grid_position",
        "finish_position", "classified_position", "status", "points", "laps_completed",
        "positions_gained",
    ),
    "driver_race_pace": RACE_KEY + (
        "driver", "team", "laps_total", "clean_laps", "median_lap_s", "mean_lap_s",
        "fastest_lap_s", "lap_std_s", "consistency_cv", "relative_pace",
        "gap_to_best_median_s",
    ),
    "tyre_stints": RACE_KEY + (
        "driver", "stint", "compound", "start_lap", "end_lap", "laps", "clean_laps",
        "fresh_tyre", "avg_clean_lap_s", "degradation_s_per_lap",
    ),
    "pit_stops": RACE_KEY + (
        "driver", "stop_number", "in_lap", "compound_before", "compound_after",
        "pit_lane_time_s", "tyre_data_known",
    ),
    "race_conditions": RACE_KEY + (
        "weather_samples", "air_temp_avg_c", "track_temp_avg_c", "track_temp_max_c",
        "humidity_avg_pct", "wind_speed_avg_ms", "rainfall_observed",
    ),
}

# Grain (unique key) of each curated dataset, enforced before publishing.
CURATED_GRAIN: dict[str, tuple[str, ...]] = {
    "race_results": RACE_KEY + ("driver",),
    "driver_race_pace": RACE_KEY + ("driver",),
    "tyre_stints": RACE_KEY + ("driver", "stint"),
    "pit_stops": RACE_KEY + ("driver", "stop_number"),
    "race_conditions": RACE_KEY,
}

# Columns that must never be null in a curated dataset.
CURATED_NOT_NULL: dict[str, tuple[str, ...]] = {
    "race_results": RACE_KEY + ("driver", "team", "points"),
    "driver_race_pace": RACE_KEY + ("driver", "clean_laps", "median_lap_s"),
    "tyre_stints": RACE_KEY + ("driver", "stint", "compound", "laps"),
    "pit_stops": RACE_KEY + ("driver", "stop_number", "in_lap"),
    "race_conditions": RACE_KEY + ("weather_samples",),
}

# Driving-style dataset produced locally from telemetry (see etl/telemetry.py).
DRIVING_STYLE_SCHEMA: tuple[str, ...] = RACE_KEY + (
    "driver", "samples", "max_speed_kph", "avg_speed_kph", "full_throttle_ratio",
    "braking_ratio", "coasting_ratio", "drs_open_ratio", "avg_rpm", "gear_changes_per_km",
)

# Sprint and qualifying classifications, extracted by the cloud season worker
# (results only; lap-level data exists for the Grand Prix session alone).
# ``session`` is 'S' (sprint) or 'Q' (qualifying). Q1-Q3 are seconds.
SESSION_RESULTS_SCHEMA: tuple[str, ...] = RACE_KEY + (
    "session", "driver", "driver_number", "full_name", "team", "position", "grid_position", "status",
    "points", "laps_completed", "q1_s", "q2_s", "q3_s",
)
SESSION_RESULTS_GRAIN: tuple[str, ...] = RACE_KEY + ("session", "driver")
SESSION_CODES = frozenset({"S", "Q"})

# Season calendar written by the worker's plan step (processed/<season>/_calendar.csv).
# The first five columns match sample_data/<season>/races.csv.
CALENDAR_COLUMNS: tuple[str, ...] = (
    "RoundNumber", "Race", "Country", "Location", "EventDate", "EventName", "EventFormat",
)

# Datasets the season worker may publish directly to the curated zone. Everything
# else in curated/ is owned by the race ETL Lambda (and its IAM role).
WORKER_CURATED_DATASETS = ("driving_style", "session_results", "telemetry_laps")
