"""Static publisher: the hosted read API as pre-computed JSON files.

Every read endpoint of the local APEX API is rendered once per season by the same
``AnalyticsService`` code and written to the private site bucket under
``data/v1/<season>/``. CloudFront serves those files; anonymous readers therefore
never run compute, and the files are bounded by construction (one race, one
driver, or one season summary per file).

Path conventions (mirrored in frontend/src/api/hosted.ts):

    summary.json  standings.json  progression.json  pace.json  tyres.json
    driving-style.json  races.json  datasets.json  validation.json  manifest.json
    races/<race>/<results|pace|stints|pit-stops|weather|driving-style>.json
    races/<race>/laps/<DRIVER>.json
    telemetry/<race>/drivers.json   telemetry/<race>/<DRIVER>/<lap>.json
    datasets/<dataset>/<race>.json

Writes are content-addressed (unchanged files are not rewritten), so republishing
a season is cheap and idempotent.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.apex_api.data import LakeQueries, RaceInfo, load_calendar
from app.apex_api.errors import ApiError
from app.apex_api.service import DATASET_DOCS, RACE_QUERIES, AnalyticsService
from etl import lake
from etl.schemas import CURATED_GRAIN, SESSION_RESULTS_GRAIN
from etl.storage import ObjectNotFound, Storage

logger = logging.getLogger(__name__)

PREFIX = "data/v1"
CACHE_CONTROL = "public, max-age=300"
PROGRESSION_TOP = 5
MAX_PREVIEW_ROWS = 5000
# Writes are independent objects: upload them in parallel (each is a HEAD + PUT
# round trip; sequentially that is hours from a distant client, minutes in parallel).
# Stays below botocore's default pool of 10 connections per client.
PUBLISH_WORKERS = 8
_TRACE_KEY = re.compile(r"race_id=(?P<race>[a-z0-9_]+)/(?P<driver>[A-Z]{3})_(?P<lap>\d{1,3})\.json$")
DATASET_GRAIN = {**{k: list(v) for k, v in CURATED_GRAIN.items()},
                 "driving_style": ["season", "round", "race_id", "driver"],
                 "session_results": list(SESSION_RESULTS_GRAIN),
                 "laps": ["season", "round", "race_id", "driver", "lap_number"]}


def season_prefix(season: int) -> str:
    return f"{PREFIX}/{season}"


@dataclass
class PublishReport:
    season: int
    files: int = 0
    written: int = 0
    bytes: int = 0
    races: int = 0
    telemetry_laps: int = 0
    warnings: list[str] = field(default_factory=list)


def season_calendar(lake_root: Path, season: int, fallback: Path | None = None) -> dict[str, RaceInfo]:
    """The worker's calendar for the season, or a checked-in calendar (2025 baseline)."""
    path = Path(lake_root) / lake.calendar_key(season)
    if path.is_file():
        return load_calendar(path)
    if fallback and fallback.is_file():
        return load_calendar(fallback)
    raise FileNotFoundError(f"no calendar for {season}: expected {lake.calendar_key(season)}")


class StaticPublisher:
    def __init__(self, site: Storage, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 workers: int = PUBLISH_WORKERS):
        self.site = site
        self.clock = clock
        self.workers = workers

    def _writer(self, season: int, report: PublishReport, meta: dict[str, Any], pool: ThreadPoolExecutor,
                pending: list[Future]):
        lock = threading.Lock()

        def put(key: str, body: bytes) -> None:
            written = self.site.put(key, body, "application/json", CACHE_CONTROL)
            with lock:
                report.written += int(written)

        def write(path: str, data: Any, **extra: Any) -> None:
            body = json.dumps({"data": data, "meta": {**meta, **{k: v for k, v in extra.items() if v is not None}}},
                              default=str, separators=(",", ":")).encode("utf-8")
            report.files += 1
            report.bytes += len(body)
            pending.append(pool.submit(put, f"{season_prefix(season)}/{path}", body))
        return write

    def publish_season(self, lake_root: Path, season: int, calendar: dict[str, RaceInfo],
                       run_items: list[dict[str, Any]], validation: dict[str, Any] | None,
                       lake_storage: Storage | None = None, pipeline_version: str = "") -> PublishReport:
        report = PublishReport(season=season)
        queries = LakeQueries(lake_root, season)
        queries.rebuild()
        svc = AnalyticsService(lambda sql, params=None: queries.query(sql, params), calendar, season, lake_root)
        published_at = self.clock().isoformat()
        meta = {"source": "aws-s3", "verified": True, "mode": "hosted", "generated_at": published_at,
                "published_at": published_at, "season": season}
        pending: list[Future] = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            write = self._writer(season, report, meta, pool, pending)
            self._render(write, svc, queries, lake_root, season, run_items, validation, lake_storage,
                         pipeline_version, published_at, report, pool)
        for future in pending:
            future.result()  # surface any upload error; nothing is silently skipped
        logger.info("season published", extra={"season": season, "files": report.files, "written": report.written})
        return report

    def _render(self, write, svc: AnalyticsService, queries: LakeQueries, lake_root: Path, season: int,
                run_items: list[dict[str, Any]], validation: dict[str, Any] | None, lake_storage: Storage | None,
                pipeline_version: str, published_at: str, report: PublishReport, pool: ThreadPoolExecutor) -> None:

        races = svc.races()
        processed = [race["race_id"] for race in races if race["processed"]]
        report.races = len(processed)
        if not processed:
            raise ValueError(f"season {season} has no processed races to publish")

        write("summary.json", svc.summary())
        write("standings.json", svc.standings())
        progression = svc.progression(PROGRESSION_TOP)
        write("progression.json", progression, total=len(progression))
        pace = svc.season_pace(1)
        write("pace.json", pace, total=len(pace))
        write("tyres.json", svc.tyres())
        style = svc.driving_style()
        write("driving-style.json", style, total=len(style))
        write("races.json", races, total=len(races))
        if validation is not None:
            write("validation.json", validation)

        for race_id in processed:
            for kind in RACE_QUERIES:
                try:
                    rows = svc.race_dataset(race_id, kind)
                except ApiError:
                    continue  # e.g. no driving-style for this race: the file is simply absent (404)
                write(f"races/{race_id}/{kind}.json", rows, total=len(rows))
            for driver in svc.lap_drivers(race_id):
                rows = svc.race_laps(race_id, driver)
                write(f"races/{race_id}/laps/{driver}.json", rows, total=len(rows), limit=len(rows), offset=0)

        self._publish_datasets(write, svc, queries, lake_root, season, processed, run_items)
        if lake_storage is not None:
            self._publish_telemetry(write, svc, lake_storage, season, report, pool)
        write("manifest.json", {"season": season, "published_at": published_at, "races": processed,
                                "files": report.files + 1, "telemetry_laps": report.telemetry_laps,
                                "pipeline_version": pipeline_version})

    def _publish_datasets(self, write, svc: AnalyticsService, queries: LakeQueries, lake_root: Path, season: int,
                          processed: list[str], run_items: list[dict[str, Any]]) -> None:
        def files(name: str) -> list[tuple[str, dict[str, Any]]]:
            if name == "laps":
                found = sorted((lake_root / "processed" / str(season)).glob("*/laps_clean.csv"))
            else:
                found = sorted((lake_root / "curated" / str(season) / name).glob("race_id=*/data.csv"))
            return [(p.relative_to(lake_root).as_posix(),
                     {"size": p.stat().st_size,
                      "last_modified": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()})
                    for p in found]

        season_runs = [r for r in run_items if str(r.get("dataset_id", "")).startswith(f"{season}/")]
        failed = [r["dataset_id"] for r in season_runs if r.get("status") != "SUCCEEDED"]
        note = (f"{len(season_runs) - len(failed)}/{len(season_runs)} race datasets SUCCEEDED"
                + (f"; not succeeded: {failed}" if failed else ""))
        catalog = svc.dataset_catalog(files, queries.dataset_columns, DATASET_GRAIN, note)
        write("datasets.json", catalog, total=len(catalog))
        for name in DATASET_DOCS:
            for race_id in processed:
                rows, total = svc.dataset_preview(name, DATASET_GRAIN[name], race_id, None, MAX_PREVIEW_ROWS, 0)
                if rows:
                    write(f"datasets/{name}/{race_id}.json", {"columns": queries.dataset_columns(name), "rows": rows},
                          total=total, limit=MAX_PREVIEW_ROWS, offset=0)

    def _publish_telemetry(self, write, svc: AnalyticsService, lake_storage: Storage, season: int,
                           report: PublishReport, pool: ThreadPoolExecutor) -> None:
        by_race: dict[str, dict[str, list[int]]] = {}
        keys = [k for k in lake_storage.list_keys(f"curated/{season}/telemetry_laps/") if _TRACE_KEY.search(k)]

        def fetch(key: str) -> tuple[str, bytes | Exception]:
            try:
                return key, lake_storage.get(key)
            except ObjectNotFound as exc:
                return key, exc

        # Separate pool for reads: the shared pool is busy with this method's own writes.
        with ThreadPoolExecutor(max_workers=self.workers) as readers:
            fetched = list(readers.map(fetch, keys))
        for key, content in fetched:
            match = _TRACE_KEY.search(key)
            race_id, driver, lap = match["race"], match["driver"], int(match["lap"])
            try:
                if isinstance(content, Exception):
                    raise content
                trace = json.loads(content)
            except (ObjectNotFound, json.JSONDecodeError) as exc:
                report.warnings.append(f"telemetry {key}: {exc}")
                continue
            write(f"telemetry/{race_id}/{driver}/{lap}.json", {**trace, "cached": True}, source="aws-telemetry")
            by_race.setdefault(race_id, {}).setdefault(driver, []).append(lap)
            report.telemetry_laps += 1
        for race_id, drivers in by_race.items():
            teams = svc.teams(race_id)
            rows = [{"driver": d, "team": teams.get(d), "laps": sorted(laps)} for d, laps in sorted(drivers.items())]
            write(f"telemetry/{race_id}/drivers.json", rows, source="aws-telemetry", total=len(rows))


def validate_and_publish(lake_root: Path, season: int, lake_storage: Storage, site: Storage,
                         run_items: list[dict[str, Any]], pipeline_version: str = "",
                         fallback_calendar: Path | None = None) -> dict[str, Any]:
    """Validate one season across races and publish it, from a local copy of the lake."""
    from app.season_validation import validate_season

    calendar = season_calendar(lake_root, season, fallback_calendar)
    queries = LakeQueries(lake_root, season)
    queries.rebuild()
    validation = validate_season(lambda sql, params=None: queries.query(sql, params), season, calendar, run_items)
    lake_storage.put(lake.season_validation_key(season),
                     json.dumps(validation, indent=2, default=str).encode(), "application/json")
    report = StaticPublisher(site).publish_season(lake_root, season, calendar, run_items, validation,
                                                  lake_storage, pipeline_version)
    return {"validation": validation, "published": True, "publish": report.__dict__}


def publish_from_lake(season: int, s3_client, bucket: str, lake_storage: Storage, site: Storage,
                      run_items: list[dict[str, Any]], workdir: Path, pipeline_version: str = "",
                      fallback_calendar: Path | None = None) -> dict[str, Any]:
    """Mirror one season from S3 (curated + processed only), then validate and publish it.
    Used by the worker's finalize step and by scripts/publish_site.py (2025 baseline)."""
    from app.apex_api.mirror import S3Mirror

    lake_root = Path(workdir) / f"lake-{season}"
    S3Mirror(s3_client, bucket, lake_root, season, ttl_s=0).refresh(force=True)
    return validate_and_publish(lake_root, season, lake_storage, site, run_items, pipeline_version,
                                fallback_calendar)
