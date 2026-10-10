"""Per-lap telemetry traces from the LOCAL telemetry dataset (read-only).

The 5.7 GB telemetry dataset is never uploaded (see docs/architecture.md). Lap
windows come from the raw laps.csv (LapStartTime .. Time, session time), samples
from telemetry/<DRIVER>.csv, sliced and downsampled with DuckDB. Results are
cached as small JSON files under <cache>/telemetry/ so a lap is computed once.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

import duckdb

from app.apex_api.data import RaceInfo
from app.apex_api.errors import ApiError
from etl.parsing import parse_duration, parse_int, parse_string

DRIVER = re.compile(r"^[A-Z]{3}$")
CACHE_VERSION = 2
DRS_OPEN = (10, 12, 14)

_SQL = """
WITH lap AS (
    SELECT CAST(LapStartTime AS INTERVAL) AS lap_start, CAST("Time" AS INTERVAL) AS lap_end,
           LapTime, Compound, TyreLife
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


class TelemetryService:
    def __init__(self, source_root: Path, season: int, cache_dir: Path):
        self.source_root = Path(source_root)
        self.season = season
        self.cache_dir = Path(cache_dir) / "telemetry"
        self._lock = threading.Lock()

    def available(self) -> bool:
        return (self.source_root / str(self.season)).is_dir()

    def _race_dir(self, race: RaceInfo) -> Path:
        folder = self.source_root / str(self.season) / race.source_folder
        if not (folder / "telemetry").is_dir():
            raise ApiError(404, "telemetry_unavailable",
                           f"No local telemetry for {race.race_id}. Telemetry is a local-only dataset "
                           f"(set F1CAP_TELEMETRY_SOURCE); it is not stored in S3 by design.")
        return folder

    def drivers(self, race: RaceInfo) -> list[str]:
        return sorted(p.stem for p in (self._race_dir(race) / "telemetry").glob("*.csv") if DRIVER.match(p.stem))

    def lap_trace(self, race: RaceInfo, driver: str, lap: int, max_points: int) -> dict[str, Any]:
        if not DRIVER.match(driver):
            raise ApiError(400, "invalid_driver", "driver must be a 3-letter code, e.g. VER")
        if not 1 <= lap <= 100:
            raise ApiError(400, "invalid_lap", "lap must be between 1 and 100")
        cache_file = self.cache_dir / race.race_id / driver / f"{lap}_{max_points}_v{CACHE_VERSION}.json"
        if cache_file.is_file():
            return {**json.loads(cache_file.read_text(encoding="utf-8")), "cached": True}

        folder = self._race_dir(race)
        telemetry_file = folder / "telemetry" / f"{driver}.csv"
        if not telemetry_file.is_file():
            raise ApiError(404, "telemetry_driver_missing", f"No telemetry file for {driver} at {race.race_id}.")
        with self._lock:  # one heavy DuckDB scan at a time keeps memory bounded
            con = duckdb.connect(database=":memory:")
            try:
                con.execute("SET memory_limit = '1GB'")
                cursor = con.execute(_SQL, {"laps": (folder / "laps.csv").as_posix(),
                                            "telemetry": telemetry_file.as_posix(),
                                            "driver": driver, "lap": float(lap), "max_points": max_points})
                rows = cursor.fetchall()
                meta = con.execute(
                    "SELECT LapTime, Compound, TyreLife FROM read_csv($laps, all_varchar = true) "
                    "WHERE Driver = $driver AND TRY_CAST(LapNumber AS DOUBLE) = $lap",
                    {"laps": (folder / "laps.csv").as_posix(), "driver": driver, "lap": float(lap)}).fetchone()
            finally:
                con.close()
        if not rows:
            raise ApiError(404, "lap_not_found",
                           f"No telemetry samples for {driver} lap {lap} at {race.race_id} "
                           "(lap missing, or no lap start/end time recorded).")
        columns = ["distance_m", "time_s", "speed_kph", "throttle_pct", "brake", "gear", "rpm", "drs_open"]
        trace = {name: [row[i] for row in rows] for i, name in enumerate(columns)}
        result = {
            "race_id": race.race_id, "driver": driver, "lap": lap,
            "lap_time_s": parse_duration(meta[0]) if meta else None,
            "compound": parse_string(meta[1]) if meta else None,
            "tyre_life": parse_int(meta[2]) if meta else None,
            "samples_total": rows[0][-1], "samples_returned": len(rows),
            "lap_distance_m": trace["distance_m"][-1],
            "max_speed_kph": max(trace["speed_kph"]), "trace": trace, "cached": False,
        }
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(result), encoding="utf-8")
        return result
