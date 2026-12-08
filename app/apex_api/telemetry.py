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

from app.apex_api.data import RaceInfo
from app.apex_api.errors import ApiError
from etl.telemetry import lap_trace

DRIVER = re.compile(r"^[A-Z]{3}$")
CACHE_VERSION = 2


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
            trace = lap_trace(folder / "laps.csv", telemetry_file, race.race_id, driver, lap, max_points)
        if trace is None:
            raise ApiError(404, "lap_not_found",
                           f"No telemetry samples for {driver} lap {lap} at {race.race_id} "
                           "(lap missing, or no lap start/end time recorded).")
        result = {**trace, "cached": False}
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(result), encoding="utf-8")
        return result
