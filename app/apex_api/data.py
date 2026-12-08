"""DuckDB query layer over the mirrored (cloud) or demo lake.

Reuses app/analytics.py's typed views and analytical SQL so the APEX API, the
static dashboard and the tests agree on every number.
"""

from __future__ import annotations

import csv
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from app.analytics import DATASETS, _TYPES, connect
from etl.lake import slugify_race
from etl.transform import PROCESSED_LAPS_COLUMNS

LAP_TYPES = {
    "season": "INTEGER", "round": "INTEGER", "driver_number": "INTEGER", "lap_number": "INTEGER",
    "lap_time_s": "DOUBLE", "sector1_s": "DOUBLE", "sector2_s": "DOUBLE", "sector3_s": "DOUBLE",
    "tyre_stint": "INTEGER", "source_stint": "INTEGER", "tyre_life": "INTEGER", "fresh_tyre": "BOOLEAN",
    "position": "INTEGER", "is_clean_lap": "BOOLEAN",
}


@dataclass(frozen=True)
class RaceInfo:
    race_id: str
    round: int
    name: str
    country: str
    location: str
    event_date: str
    source_folder: str
    event_format: str = ""   # "" when the calendar does not record it (the 2025 sample calendar)


def load_calendar(path: Path) -> dict[str, RaceInfo]:
    races: dict[str, RaceInfo] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            race_id = slugify_race(row["Race"])
            pretty = race_id.replace("_", " ").title().replace("Sao", "São")
            name = row.get("EventName") or f"{pretty} Grand Prix"
            races[race_id] = RaceInfo(race_id, int(row["RoundNumber"]), name, row["Country"], row["Location"],
                                      row["EventDate"][:10], row["Race"], row.get("EventFormat") or "")
    return races


class LakeQueries:
    """Thread-safe access: a fresh cursor per query, connection rebuilt after refreshes."""

    def __init__(self, lake_root: Path, season: int):
        self.lake_root = Path(lake_root)
        self.season = season
        self._lock = threading.Lock()
        self._con: duckdb.DuckDBPyConnection | None = None

    def rebuild(self) -> None:
        with self._lock:
            con = connect(self.lake_root, self.season, materialize=True)
            files = sorted((self.lake_root / "processed" / str(self.season)).glob("*/laps_clean.csv"))
            if files:
                file_list = ", ".join(f"'{p.as_posix()}'" for p in files)
                cols = "{" + ", ".join(f"'{c}': '{LAP_TYPES.get(c, 'VARCHAR')}'" for c in PROCESSED_LAPS_COLUMNS) + "}"
                con.execute(f"CREATE TABLE laps AS SELECT * FROM read_csv([{file_list}], header = true, "
                            f"columns = {cols}, nullstr = '')")
            else:
                empty = ", ".join(f"CAST(NULL AS {LAP_TYPES.get(c, 'VARCHAR')}) AS {c}" for c in PROCESSED_LAPS_COLUMNS)
                con.execute(f"CREATE TABLE laps AS SELECT {empty} WHERE FALSE")
            old, self._con = self._con, con
            if old is not None:
                old.close()

    def query(self, sql: str, params: list | None = None) -> list[dict[str, Any]]:
        if self._con is None:
            self.rebuild()
        with self._lock:
            cursor = self._con.cursor()
        try:
            result = cursor.execute(sql, params or [])
            names = [d[0] for d in result.description]
            return [dict(zip(names, row)) for row in result.fetchall()]
        finally:
            cursor.close()

    def scalar(self, sql: str, params: list | None = None) -> Any:
        rows = self.query(sql, params)
        return next(iter(rows[0].values())) if rows else None

    def dataset_columns(self, dataset: str) -> list[dict[str, str]]:
        if dataset == "laps":
            return [{"name": c, "type": LAP_TYPES.get(c, "VARCHAR")} for c in PROCESSED_LAPS_COLUMNS]
        return [{"name": c, "type": _TYPES.get(c, "VARCHAR")} for c in DATASETS[dataset]]
