"""Extraction of historical seasons from FastF1, for the cloud season worker.

Produces exactly what the reference project's extraction produced
(``session.laps / results / weather_data`` written with ``DataFrame.to_csv``), so
the existing raw contracts and the unchanged race ETL apply to every season.

FastF1 and pandas are imported lazily: the race ETL Lambda and the unit tests
never need them. Everything FastF1-specific lives in ``FastF1Source``; the worker
talks to the ``RaceSource`` protocol, which the tests implement with fixtures.

Source limitations found during measurement (2026-10-12), recorded in
docs/multi-season-processing.md:

* the F1 live-timing schedule index for 2024 lists only 15 of 24 rounds, so the
  schedule is cross-checked between backends and the most complete one is used;
* raw.githubusercontent.com (FastF1's own schedule backend) can be unreachable
  from some networks, so its failure is not fatal.
"""

from __future__ import annotations

import csv
import io
import logging
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from etl import lake
from etl.parsing import parse_duration, parse_float, parse_int, parse_string
from etl.retry import TransientError
from etl.schemas import SESSION_RESULTS_SCHEMA

logger = logging.getLogger(__name__)

SPRINT_FORMATS = frozenset({"sprint", "sprint_shootout", "sprint_qualifying"})
SCHEDULE_BACKENDS = ("fastf1", "ergast", "f1timing")  # tried in this order; most complete wins
NETWORK_TIMEOUT_S = 60.0
# Sprint points have never exceeded 8-7-6-5-4-3-2-1 (= 36) since sprints began in 2021.
MAX_SPRINT_POINTS_TOTAL = 36.0


class ExtractionError(Exception):
    """The source does not have usable data for this race. Not retryable."""


@dataclass(frozen=True)
class EventInfo:
    round: int
    event_name: str
    race_id: str
    folder: str
    country: str
    location: str
    event_date: str          # YYYY-MM-DD of the Grand Prix
    event_format: str

    @property
    def has_sprint(self) -> bool:
        return self.event_format in SPRINT_FORMATS

    @property
    def name(self) -> str:
        return self.event_name

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class RaceExtract:
    files: dict[str, bytes]                  # laps.csv, results.csv, weather.csv
    telemetry_dir: Path | None = None        # <DRIVER>.csv merged telemetry, when requested
    provenance: dict[str, Any] = field(default_factory=dict)


class RaceSource(Protocol):
    def schedule(self, season: int) -> tuple[list[EventInfo], dict[str, Any]]: ...
    def race(self, season: int, event: EventInfo, telemetry: bool, workdir: Path) -> RaceExtract: ...
    def session_results(self, season: int, event: EventInfo, code: str) -> bytes | None: ...
    def describe(self) -> dict[str, Any]: ...


def folder_name(event_name: str) -> str:
    """Reference-project folder convention ('São Paulo Grand Prix' -> 'são_paulo')."""
    return event_name.replace(" Grand Prix", "").lower().replace(" ", "_")


def completed_events(events: list[EventInfo], today: date | None = None) -> list[EventInfo]:
    """Only events whose Grand Prix is at least a day in the past have final data."""
    cutoff = (today or datetime.now(timezone.utc).date()) - timedelta(days=1)
    return [event for event in events if date.fromisoformat(event.event_date) <= cutoff]


def calendar_csv(events: list[EventInfo]) -> bytes:
    """processed/<season>/_calendar.csv (first five columns match sample_data/<season>/races.csv)."""
    from etl.schemas import CALENDAR_COLUMNS

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CALENDAR_COLUMNS)
    for event in sorted(events, key=lambda e: e.round):
        writer.writerow([event.round, event.folder, event.country, event.location, f"{event.event_date} 00:00:00",
                         event.event_name, event.event_format])
    return buffer.getvalue().encode("utf-8")


def session_results_rows(content: bytes, season: int, round_number: int, race_id: str,
                         session: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Typed sprint/qualifying rows from a FastF1 results CSV, plus validation errors."""
    errors: list[str] = []
    try:
        raw = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    except (UnicodeDecodeError, csv.Error) as exc:
        return [], [f"{session}: unreadable results CSV ({exc})"]
    required = {"Abbreviation", "DriverNumber", "TeamName", "Position"}
    if not raw or required - set(raw[0]):
        return [], [f"{session}: missing columns {sorted(required - set(raw[0] if raw else {}))}"]
    if not 10 <= len(raw) <= 30:
        errors.append(f"{session}: {len(raw)} result rows outside [10, 30]")
    rows: list[dict[str, Any]] = []
    for line in raw:
        try:
            rows.append({
                "season": season, "round": round_number, "race_id": race_id, "session": session,
                "driver": parse_string(line.get("Abbreviation")),
                "driver_number": parse_int(line.get("DriverNumber")),
                "full_name": parse_string(line.get("FullName")),
                "team": parse_string(line.get("TeamName")),
                "position": parse_int(line.get("Position")),
                "grid_position": parse_int(line.get("GridPosition")) if session == "S" else None,
                "status": parse_string(line.get("Status")),
                "points": parse_float(line.get("Points")) if session == "S" else None,
                "laps_completed": parse_int(line.get("Laps")) if session == "S" else None,
                "q1_s": parse_duration(line.get("Q1")) if session == "Q" else None,
                "q2_s": parse_duration(line.get("Q2")) if session == "Q" else None,
                "q3_s": parse_duration(line.get("Q3")) if session == "Q" else None,
            })
        except ValueError as exc:
            errors.append(f"{session}: malformed value ({exc})")
    drivers = [row["driver"] for row in rows]
    if any(driver is None for driver in drivers) or len(set(drivers)) != len(drivers):
        errors.append(f"{session}: missing or duplicate driver codes")
    if session == "S":
        total = sum(row["points"] or 0.0 for row in rows)
        if total > MAX_SPRINT_POINTS_TOTAL or any((row["points"] or 0) < 0 for row in rows):
            errors.append(f"{session}: implausible sprint points total {total}")
    for row in rows:
        for column in ("q1_s", "q2_s", "q3_s"):
            if row[column] is not None and not 40 <= row[column] <= 200:
                errors.append(f"{session}: implausible {column} {row[column]} for {row['driver']}")
    assert all(tuple(row) == SESSION_RESULTS_SCHEMA for row in rows)
    return rows, errors


class FastF1Source:
    """FastF1-backed source. Network failures surface as TransientError (retried by the worker)."""

    def __init__(self, cache_dir: Path, backends: tuple[str, ...] = SCHEDULE_BACKENDS,
                 socket_timeout_s: float = NETWORK_TIMEOUT_S):
        import socket

        import fastf1  # noqa: PLC0415 - heavy, optional dependency

        # FastF1 sets no timeout on most HTTP calls; urllib3 then falls back to the
        # socket default, so this bounds every request instead of hanging until the
        # Lambda timeout.
        socket.setdefaulttimeout(socket_timeout_s)
        self.backends = tuple(b for b in backends if b in SCHEDULE_BACKENDS) or SCHEDULE_BACKENDS
        self.fastf1 = fastf1
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        fastf1.Cache.enable_cache(str(self.cache_dir))
        fastf1.set_log_level("WARNING")
        # The Lambda JSON log handler sits on the root logger at INFO; keep FastF1's
        # per-request INFO chatter out of CloudWatch (warnings still pass).
        for name in ("fastf1", "fastf1.core", "fastf1.api", "fastf1.req", "fastf1.events", "fastf1.ergast"):
            logging.getLogger(name).setLevel(logging.WARNING)
        self.backend: str | None = None

    def describe(self) -> dict[str, Any]:
        return {"tool": "fastf1", "fastf1_version": self.fastf1.__version__, "schedule_backend": self.backend}

    def clear_cache(self) -> None:
        """Bound disk use in Lambda's /tmp: the durable cache is the raw zone in S3."""
        shutil.rmtree(self.cache_dir, ignore_errors=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.fastf1.Cache.enable_cache(str(self.cache_dir))

    def schedule(self, season: int) -> tuple[list[EventInfo], dict[str, Any]]:
        attempts: dict[str, Any] = {}
        best: tuple[str, Any] | None = None
        for backend in self.backends:
            try:
                frame = self.fastf1.get_event_schedule(season, include_testing=False, backend=backend)
            except Exception as exc:  # noqa: BLE001 - one backend failing is expected; recorded below
                attempts[backend] = f"error: {type(exc).__name__}"
                continue
            attempts[backend] = len(frame)
            if len(frame) and (best is None or len(frame) > len(best[1])):
                best = (backend, frame)
        if best is None:
            raise TransientError(f"no schedule backend answered for {season}: {attempts}")
        self.backend, frame = best
        events = []
        for _, row in frame.iterrows():
            if int(row["RoundNumber"]) < 1:
                continue
            folder = folder_name(str(row["EventName"]))
            events.append(EventInfo(
                round=int(row["RoundNumber"]), event_name=str(row["EventName"]),
                race_id=lake.slugify_race(folder), folder=folder, country=str(row.get("Country", "")),
                location=str(row.get("Location", "")), event_date=row["EventDate"].strftime("%Y-%m-%d"),
                event_format=str(row.get("EventFormat", "conventional")),
            ))
        counts = {b: c for b, c in attempts.items() if isinstance(c, int)}
        provenance = {"schedule_backend": self.backend, "backend_event_counts": attempts,
                      "backends_disagree": len(set(counts.values())) > 1}
        return sorted(events, key=lambda e: e.round), provenance

    def _session(self, season: int, event: EventInfo, code: str):
        return self.fastf1.get_session(season, event.round, code, backend=self.backend or "ergast")

    def race(self, season: int, event: EventInfo, telemetry: bool, workdir: Path) -> RaceExtract:
        import requests  # noqa: PLC0415 - FastF1 dependency

        try:
            session = self._session(season, event, "R")
            session.load(laps=True, telemetry=telemetry, weather=True, messages=False)
            laps, results, weather = session.laps, session.results, session.weather_data
        except (requests.ConnectionError, requests.Timeout, TimeoutError) as exc:
            raise TransientError(f"network error loading {season} {event.event_name}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - FastF1 raises many types for missing data
            raise ExtractionError(f"FastF1 could not load {season} {event.event_name}: {type(exc).__name__}: {exc}") from exc
        if laps is None or len(laps) == 0:
            raise ExtractionError(f"no lap timing data available from the source for {season} {event.event_name}")
        if results is None or len(results) == 0 or weather is None or len(weather) == 0:
            raise ExtractionError(f"results or weather missing from the source for {season} {event.event_name}")
        files = {
            "laps.csv": laps.to_csv(index=False).encode("utf-8"),
            "results.csv": results.to_csv(index=False).encode("utf-8"),
            "weather.csv": weather.to_csv(index=False).encode("utf-8"),
        }
        provenance: dict[str, Any] = {"session": "R", "laps": len(laps), "results": len(results),
                                      "weather_samples": len(weather)}
        telemetry_dir = None
        if telemetry:
            telemetry_dir = Path(workdir) / "telemetry"
            telemetry_dir.mkdir(parents=True, exist_ok=True)
            written, failed = [], {}
            for number in session.drivers:
                code = session.get_driver(number)["Abbreviation"]
                driver_laps = laps.pick_drivers(number)
                if driver_laps.empty:
                    continue
                try:
                    # Same call as the reference extraction: car data merged with position data.
                    driver_laps.get_telemetry().to_csv(telemetry_dir / f"{code}.csv", index=False)
                    written.append(code)
                except Exception as exc:  # noqa: BLE001 - one driver's telemetry must not fail the race
                    failed[code] = f"{type(exc).__name__}: {str(exc)[:200]}"
            provenance["telemetry_drivers"] = written
            provenance["telemetry_failures"] = failed
        return RaceExtract(files=files, telemetry_dir=telemetry_dir, provenance=provenance)

    def session_results(self, season: int, event: EventInfo, code: str) -> bytes | None:
        import requests  # noqa: PLC0415

        try:
            session = self._session(season, event, code)
        except ValueError:
            return None  # the event has no such session
        try:
            session.load(laps=False, telemetry=False, weather=False, messages=False)
            results = session.results
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise TransientError(f"network error loading {season} {event.event_name} {code}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            logger.warning("session results unavailable", extra={"season": season, "event": event.event_name,
                                                                 "session": code, "error": repr(exc)})
            return None
        if results is None or len(results) == 0:
            return None
        return results.to_csv(index=False).encode("utf-8")
