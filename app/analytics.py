"""Local DuckDB query layer over the curated zone.

Reads the hive-style curated CSVs (either the local data lake or a local mirror
of the S3 curated prefix produced by scripts/sync_curated.py) with explicit column
types, then creates the analytical views in app/sql/analytics_views.sql.

This replaces Athena for the demo: queries run on the laptop, so there are no
per-query scan charges (see docs/cost-report.md).
"""

from __future__ import annotations

import logging
from pathlib import Path

import duckdb

from etl.schemas import CURATED_SCHEMAS, DRIVING_STYLE_SCHEMA, SESSION_RESULTS_SCHEMA

logger = logging.getLogger(__name__)

SQL_DIR = Path(__file__).resolve().parent / "sql"

# Explicit DuckDB types per curated column; anything not listed is VARCHAR.
_TYPES: dict[str, str] = {
    "season": "INTEGER", "round": "INTEGER", "driver_number": "INTEGER",
    "grid_position": "INTEGER", "finish_position": "INTEGER", "points": "DOUBLE",
    "laps_completed": "INTEGER", "positions_gained": "INTEGER",
    "laps_total": "INTEGER", "clean_laps": "INTEGER", "median_lap_s": "DOUBLE",
    "mean_lap_s": "DOUBLE", "fastest_lap_s": "DOUBLE", "lap_std_s": "DOUBLE",
    "consistency_cv": "DOUBLE", "relative_pace": "DOUBLE", "gap_to_best_median_s": "DOUBLE",
    "stint": "INTEGER", "start_lap": "INTEGER", "end_lap": "INTEGER", "laps": "INTEGER",
    "fresh_tyre": "BOOLEAN", "avg_clean_lap_s": "DOUBLE", "degradation_s_per_lap": "DOUBLE",
    "stop_number": "INTEGER", "in_lap": "INTEGER", "pit_lane_time_s": "DOUBLE",
    "tyre_data_known": "BOOLEAN", "weather_samples": "INTEGER", "air_temp_avg_c": "DOUBLE",
    "track_temp_avg_c": "DOUBLE", "track_temp_max_c": "DOUBLE", "humidity_avg_pct": "DOUBLE",
    "wind_speed_avg_ms": "DOUBLE", "rainfall_observed": "BOOLEAN",
    "samples": "BIGINT", "max_speed_kph": "DOUBLE", "avg_speed_kph": "DOUBLE",
    "full_throttle_ratio": "DOUBLE", "braking_ratio": "DOUBLE", "coasting_ratio": "DOUBLE",
    "drs_open_ratio": "DOUBLE", "avg_rpm": "DOUBLE", "gear_changes_per_km": "DOUBLE",
    "position": "INTEGER", "q1_s": "DOUBLE", "q2_s": "DOUBLE", "q3_s": "DOUBLE",
}

DATASETS: dict[str, tuple[str, ...]] = {**CURATED_SCHEMAS, "driving_style": DRIVING_STYLE_SCHEMA,
                                        "session_results": SESSION_RESULTS_SCHEMA}


def _columns_clause(columns: tuple[str, ...]) -> str:
    pairs = ", ".join(f"'{name}': '{_TYPES.get(name, 'VARCHAR')}'" for name in columns)
    return "{" + pairs + "}"


def connect(lake_root: Path, season: int, materialize: bool = False) -> duckdb.DuckDBPyConnection:
    """In-memory DuckDB with one typed view per curated dataset + analytical views.

    materialize=True loads each dataset into an in-memory table once (the curated
    zone is a few MB), so repeated API queries don't re-parse CSV files.
    """
    con = duckdb.connect(database=":memory:")
    for dataset, columns in DATASETS.items():
        folder = Path(lake_root) / "curated" / str(season) / dataset
        files = sorted(folder.glob("race_id=*/data.csv"))
        if not files:
            # Keep every view defined so the analytical SQL always compiles.
            empty = ", ".join(f"CAST(NULL AS {_TYPES.get(c, 'VARCHAR')}) AS {c}" for c in columns)
            con.execute(f"CREATE {'TABLE' if materialize else 'VIEW'} {dataset} AS SELECT {empty} WHERE FALSE")
            logger.info("no curated files for dataset", extra={"dataset": dataset})
            continue
        file_list = ", ".join(f"'{path.as_posix()}'" for path in files)
        con.execute(
            f"CREATE {'TABLE' if materialize else 'VIEW'} {dataset} AS SELECT * FROM read_csv([{file_list}], "
            f"header = true, columns = {_columns_clause(columns)}, "
            f"nullstr = '', hive_partitioning = false)"
        )
    con.execute((SQL_DIR / "analytics_views.sql").read_text(encoding="utf-8"))
    return con


def query(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> list[dict]:
    """Run a query and return rows as dicts (small results only)."""
    cursor = con.execute(sql, params or [])
    names = [description[0] for description in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]
