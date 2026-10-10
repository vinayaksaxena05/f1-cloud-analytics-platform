"""APEX local API (FastAPI).

Run: python -m uvicorn app.apex_api.main:create_app --factory --host 127.0.0.1 --port 8077

Binds to 127.0.0.1 only (see scripts/run-apex.ps1). OpenAPI docs: /api/docs.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Query, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from app.apex_api.cloud_ops import CloudOps  # noqa: E402
from app.apex_api.data import LakeQueries, RaceInfo, load_calendar  # noqa: E402
from app.apex_api.errors import ApiError, from_aws, mask  # noqa: E402
from app.apex_api.mirror import S3Mirror  # noqa: E402
from app.apex_api.models import (  # noqa: E402
    DatasetInfo, Envelope, ErrorBody, LapTrace, Meta, RaceListItem, RunStatus, SeasonSummary,
)
from app.apex_api.settings import Settings, load_settings  # noqa: E402
from app.apex_api.telemetry import TelemetryService  # noqa: E402
from etl.schemas import CURATED_GRAIN, CURATED_SCHEMAS  # noqa: E402

logger = logging.getLogger("apex.api")

DATASET_DOCS = {
    "race_results": ("Official classification per driver: grid, finish, status, points.", "Lambda ETL"),
    "driver_race_pace": ("Clean-lap pace and consistency per driver per race.", "Lambda ETL"),
    "tyre_stints": ("Tyre sets per driver: compound, laps, average clean lap, degradation slope.", "Lambda ETL"),
    "pit_stops": ("Pit stops (tyre changes) with pit-lane time; pit-lane passes excluded.", "Lambda ETL"),
    "race_conditions": ("Weather summary per race.", "Lambda ETL"),
    "driving_style": ("Telemetry-derived driving-style ratios per driver per race.", "local DuckDB telemetry job"),
    "laps": ("Every lap, typed, with clean-lap classification and exclusion reason.", "Lambda ETL"),
}
DATASET_GRAIN = {**{k: list(v) for k, v in CURATED_GRAIN.items()},
                 "driving_style": ["season", "round", "race_id", "driver"],
                 "laps": ["season", "round", "race_id", "driver", "lap_number"]}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class State:
    """Process-wide services, created once at startup."""

    def __init__(self, settings: Settings):
        self.s = settings
        self.calendar: dict[str, RaceInfo] = load_calendar(settings.calendar_csv)
        self.queries = LakeQueries(settings.lake_root, settings.season)
        self.telemetry = TelemetryService(settings.telemetry_source, settings.season, settings.cache_dir)
        self.mirror: S3Mirror | None = None
        self.ops: CloudOps | None = None
        self.account_id: str | None = None
        self.aws_error: ApiError | None = None
        self.refresh_error: ApiError | None = None
        self._built_for: str | None = None  # mirror sync the in-memory tables were built from
        self._lock = threading.Lock()
        if settings.mode == "cloud":
            self._init_aws()

    def _init_aws(self) -> None:
        from etl.aws import client, enable_sdk_retries
        enable_sdk_retries()  # bounded standard-mode retries for throttling/5xx
        try:
            self.account_id = client("sts", self.s.region).get_caller_identity()["Account"]
        except Exception as exc:  # noqa: BLE001
            self.aws_error = from_aws(exc, "STS GetCallerIdentity")
            logger.error("AWS unavailable: %s", self.aws_error.message)
            return
        bucket = self.s.bucket(self.account_id)
        self.mirror = S3Mirror(client("s3", self.s.region), bucket, self.s.cache_dir, self.s.season, self.s.mirror_ttl_s)
        self.ops = CloudOps(lambda name: client(name, self.s.region), self.s, self.account_id)

    # -- data freshness ------------------------------------------------------
    def ensure_data(self, force: bool = False) -> None:
        if self.s.mode == "demo":
            if not (self.s.demo_lake / "curated").is_dir():
                raise ApiError(503, "demo_lake_missing",
                               "Demo lake not built. Run scripts/run-apex.ps1 -Mode demo (it builds it locally).")
            return
        if self.aws_error:
            raise self.aws_error
        assert self.mirror is not None
        try:
            self.mirror.refresh(force=force)
            self.refresh_error = None
            synced_at = self.mirror.index().get("synced_at")
            with self._lock:
                if self.queries._con is None or synced_at != self._built_for:
                    self.queries.rebuild()
                    self._built_for = synced_at
        except ApiError as error:
            self.refresh_error = error
            if not self.mirror.index().get("objects"):
                raise  # nothing cached: an honest failure, not an empty success
            if self.queries._con is None:
                self.queries.rebuild()

    def meta(self, source: str | None = None, **extra: Any) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "source": source or self.s.data_source,
            "verified": (source or self.s.data_source) != "local-demo",
            "mode": self.s.mode, "generated_at": _now(),
        }
        if self.s.mode == "cloud" and self.mirror and (source or "aws-s3") == "aws-s3":
            index = self.mirror.index()
            meta["synced_at"] = index.get("synced_at")
            age = self.mirror.age_s()
            meta["cache_age_s"] = round(age, 1) if age is not None else None
            if self.refresh_error:
                meta["stale"] = True
                meta["warning"] = f"Latest S3 refresh failed ({self.refresh_error.code}); serving cached data."
        if self.s.mode == "demo":
            meta["warning"] = "LOCAL DEMO DATA - built from 3 sample races on this machine, not the deployed platform."
        meta.update({k: v for k, v in extra.items() if v is not None})
        return meta

    def race(self, race_id: str) -> RaceInfo:
        race = self.calendar.get(race_id)
        if race is None:
            raise ApiError(404, "race_not_found", f"Unknown race '{race_id}'. See /api/races.")
        return race


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(
        title="APEX - F1 Cloud Analytics API",
        version="1.0.0",
        description="Local read API over the deployed F1 Cloud Analytics Platform (S3, DynamoDB, Lambda, "
                    "SQS, CloudWatch) and the local telemetry dataset. Creates no AWS resources.",
        docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None,
        responses={400: {"model": ErrorBody}, 403: {"model": ErrorBody}, 404: {"model": ErrorBody},
                   503: {"model": ErrorBody}},
    )
    app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:5177", "http://localhost:5177",
                                                      "http://127.0.0.1:5173", "http://localhost:5173"],
                       allow_methods=["GET", "POST"], allow_headers=["*"])
    state = State(settings)
    app.state.apex = state
    season = settings.season

    @app.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"error": "request_failed", "code": exc.code,
                                                            "message": exc.message})

    @app.exception_handler(Exception)
    async def unexpected_handler(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error")
        return JSONResponse(status_code=500, content={"error": "request_failed", "code": "internal_error",
                                                     "message": mask(type(exc).__name__)})

    def q(sql: str, params: list | None = None) -> list[dict[str, Any]]:
        state.ensure_data()
        return state.queries.query(sql, params)

    def check_season(value: int) -> None:
        if value != season:
            raise ApiError(404, "season_not_available", f"Only season {season} is processed.")

    def page(rows: list, limit: int, offset: int) -> tuple[list, dict[str, int]]:
        return rows[offset:offset + limit], {"total": len(rows), "limit": limit, "offset": offset}

    # ------------------------------------------------------------------ health
    @app.get("/api/health", tags=["system"], summary="Liveness plus honest backend status")
    def health() -> dict[str, Any]:
        aws: dict[str, Any] = {"mode": settings.mode, "region": settings.region}
        if settings.mode == "cloud":
            aws["authenticated"] = state.account_id is not None
            aws["account"] = mask(state.account_id) if state.account_id else None
            aws["error"] = {"code": state.aws_error.code, "message": state.aws_error.message} if state.aws_error else None
            if state.mirror:
                index = state.mirror.index()
                aws["mirror"] = {"objects": len(index.get("objects", {})), "synced_at": index.get("synced_at"),
                                 "refresh_error": state.refresh_error.message if state.refresh_error else None}
        return {"status": "ok", "api": "apex", "version": app.version, "mode": settings.mode,
                "data_source": settings.data_source, "aws": aws,
                "telemetry": {"available": state.telemetry.available(),
                              "source": "local disk (read-only)" if state.telemetry.available() else None}}

    @app.post("/api/refresh", tags=["system"], summary="Force a refresh of the local S3 mirror")
    def refresh() -> dict[str, Any]:
        state.ensure_data(force=True)
        report = state.mirror.last_report if state.mirror else None
        return {"data": report.__dict__ if report else None, "meta": state.meta()}

    # ------------------------------------------------------------------ season
    @app.get("/api/season/{season_id}/summary", response_model=Envelope[SeasonSummary], tags=["season"])
    def season_summary(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        counts = q("SELECT COUNT(DISTINCT race_id) AS races, COUNT(DISTINCT driver) AS drivers, "
                   "COUNT(DISTINCT team) AS teams FROM race_results")[0]
        laps = q("SELECT COUNT(*) AS laps, COUNT(*) FILTER (WHERE is_clean_lap) AS clean FROM laps")[0]
        stops = q("SELECT COUNT(*) AS n FROM pit_stops")[0]["n"]
        leader = q("SELECT driver, full_name, latest_team AS team, points, wins FROM vw_driver_standings "
                   "ORDER BY standing, driver LIMIT 1")
        team = q("SELECT team, points, wins FROM vw_team_standings ORDER BY standing LIMIT 1")
        latest = q("SELECT race_id, round, driver AS winner, team FROM race_results WHERE finish_position = 1 "
                   "ORDER BY round DESC LIMIT 1")
        markers = sorted((settings.lake_root / "processed" / str(season)).glob("*/_SUCCESS.json"))
        last = max((json.loads(p.read_text(encoding="utf-8")).get("completed_at", "") for p in markers), default=None)
        if latest:
            latest[0]["name"] = state.race(latest[0]["race_id"]).name
        summary = {"season": season, "races_in_calendar": len(state.calendar), "races_processed": counts["races"],
                   "drivers": counts["drivers"], "teams": counts["teams"], "laps": laps["laps"],
                   "clean_laps": laps["clean"], "pit_stops": stops, "leader": leader[0] if leader else None,
                   "constructor_leader": team[0] if team else None, "latest_race": latest[0] if latest else None,
                   "last_processed_at": last or None}
        return {"data": summary, "meta": state.meta()}

    @app.get("/api/season/{season_id}/standings", tags=["season"], summary="Driver and constructor standings")
    def standings(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        drivers = q("SELECT standing, driver, full_name, latest_team AS team, points, wins, podiums, races "
                    "FROM vw_driver_standings ORDER BY standing, driver")
        teams = q("SELECT standing, team, points, wins, avg_finish_position FROM vw_team_standings ORDER BY standing")
        return {"data": {"drivers": drivers, "teams": teams, "points_basis": "Grand Prix points (no sprints)"},
                "meta": state.meta()}

    @app.get("/api/season/{season_id}/progression", tags=["season"], summary="Cumulative points by round")
    def progression(season_id: int, top: int = Query(5, ge=1, le=25)) -> dict[str, Any]:
        check_season(season_id)
        rows = q("""
            SELECT p.driver, p.round, p.race_id, p.points, p.cumulative_points, p.standing
            FROM vw_championship_progression AS p
            WHERE p.driver IN (SELECT driver FROM vw_driver_standings ORDER BY standing, driver LIMIT ?)
            ORDER BY p.round, p.driver""", [top])
        return {"data": rows, "meta": state.meta(total=len(rows))}

    @app.get("/api/season/{season_id}/pace", tags=["season"], summary="Season pace & consistency per driver")
    def season_pace(season_id: int, min_races: int = Query(5, ge=1, le=24)) -> dict[str, Any]:
        check_season(season_id)
        rows = q("SELECT driver, latest_team AS team, races_with_pace, clean_laps, avg_relative_pace, "
                 "median_gap_to_best_s, avg_consistency_cv FROM vw_driver_season_pace "
                 "WHERE races_with_pace >= ? ORDER BY avg_relative_pace", [min_races])
        return {"data": rows, "meta": state.meta(total=len(rows))}

    @app.get("/api/season/{season_id}/tyres", tags=["season"], summary="Degradation by compound + team pit lane")
    def season_tyres(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        return {"data": {
            "compounds": q("SELECT * FROM vw_tyre_degradation_by_compound ORDER BY compound"),
            "pit_lane": q("SELECT team, timed_stops, median_pit_lane_time_s, fastest_pit_lane_time_s "
                          "FROM vw_team_pit_lane_times ORDER BY median_pit_lane_time_s"),
            "note": "Degradation slope includes fuel burn-off; compare compounds relative to each other."},
            "meta": state.meta()}

    @app.get("/api/season/{season_id}/driving-style", tags=["season"], summary="Telemetry-derived style per driver")
    def season_style(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        rows = q("""SELECT driver, COUNT(*) AS races, AVG(full_throttle_ratio) AS full_throttle_ratio,
                           AVG(braking_ratio) AS braking_ratio, AVG(coasting_ratio) AS coasting_ratio,
                           AVG(drs_open_ratio) AS drs_open_ratio, AVG(gear_changes_per_km) AS gear_changes_per_km,
                           MAX(max_speed_kph) AS top_speed_kph
                    FROM driving_style GROUP BY driver ORDER BY driver""")
        return {"data": rows, "meta": state.meta(total=len(rows))}

    # ------------------------------------------------------------------ races
    @app.get("/api/races", response_model=Envelope[list[RaceListItem]], tags=["races"])
    def races() -> dict[str, Any]:
        winners = {r["race_id"]: r for r in q(
            "SELECT race_id, driver, team, laps_completed FROM race_results WHERE finish_position = 1")}
        poles = {r["race_id"]: r["driver"] for r in q("SELECT race_id, driver FROM race_results WHERE grid_position = 1")}
        rain = {r["race_id"]: r["rainfall_observed"] for r in q("SELECT race_id, rainfall_observed FROM race_conditions")}
        items = []
        for race in sorted(state.calendar.values(), key=lambda r: r.round):
            winner = winners.get(race.race_id)
            items.append({**race.__dict__, "processed": race.race_id in winners or race.race_id in rain,
                          "winner": winner["driver"] if winner else None,
                          "winner_team": winner["team"] if winner else None,
                          "pole": poles.get(race.race_id), "rainfall": rain.get(race.race_id),
                          "laps": winner["laps_completed"] if winner else None})
        return {"data": items, "meta": state.meta(total=len(items))}

    race_queries = {
        "results": ("SELECT * EXCLUDE (season) FROM race_results WHERE race_id = ? "
                    "ORDER BY finish_position NULLS LAST, driver"),
        "pace": "SELECT * EXCLUDE (season) FROM driver_race_pace WHERE race_id = ? ORDER BY median_lap_s",
        "stints": "SELECT * EXCLUDE (season) FROM tyre_stints WHERE race_id = ? ORDER BY driver, stint",
        "pit-stops": "SELECT * EXCLUDE (season) FROM pit_stops WHERE race_id = ? ORDER BY in_lap, driver",
        "weather": "SELECT * EXCLUDE (season) FROM race_conditions WHERE race_id = ?",
        "driving-style": "SELECT * EXCLUDE (season) FROM driving_style WHERE race_id = ? ORDER BY driver",
    }

    def make_race_route(kind: str, sql: str) -> None:
        @app.get(f"/api/races/{{race_id}}/{kind}", tags=["races"], name=f"race_{kind.replace('-', '_')}",
                 summary=f"Per-race {kind.replace('-', ' ')}")
        def route(race_id: str) -> dict[str, Any]:
            race = state.race(race_id)
            rows = q(sql, [race.race_id])
            if not rows:
                raise ApiError(404, "race_not_processed", f"No {kind} data for {race.race_id} in the curated zone.")
            return {"data": rows, "meta": state.meta(total=len(rows))}

    for kind, sql in race_queries.items():
        make_race_route(kind, sql)

    @app.get("/api/races/{race_id}/laps", tags=["races"], summary="Lap-by-lap times (processed zone)")
    def race_laps(race_id: str, driver: str | None = Query(None, pattern="^[A-Z]{3}$"),
                  limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        race = state.race(race_id)
        sql = ("SELECT driver, team, lap_number, lap_time_s, sector1_s, sector2_s, sector3_s, tyre_stint, compound, "
               "tyre_life, position, is_clean_lap, exclusion_reason FROM laps WHERE race_id = ?")
        params: list[Any] = [race.race_id]
        if driver:
            sql += " AND driver = ?"
            params.append(driver)
        rows = q(sql + " ORDER BY driver, lap_number", params)
        if not rows:
            raise ApiError(404, "laps_not_found", f"No laps for {race.race_id}{' / ' + driver if driver else ''}.")
        data, info = page(rows, limit, offset)
        return {"data": data, "meta": state.meta(**info)}

    # ------------------------------------------------------------------ telemetry
    @app.get("/api/telemetry/{race_id}/drivers", tags=["telemetry"], summary="Drivers with local telemetry")
    def telemetry_drivers(race_id: str) -> dict[str, Any]:
        race = state.race(race_id)
        drivers = state.telemetry.drivers(race)
        teams = {r["driver"]: r["team"] for r in q("SELECT driver, team FROM race_results WHERE race_id = ?",
                                                    [race.race_id])}
        data = [{"driver": d, "team": teams.get(d)} for d in drivers]
        return {"data": data, "meta": state.meta(source="local-telemetry", total=len(data))}

    @app.get("/api/telemetry/{race_id}/{driver}/laps/{lap}", response_model=Envelope[LapTrace], tags=["telemetry"],
             summary="Distance-based telemetry trace for one lap (downsampled)")
    def telemetry_lap(race_id: str, driver: str, lap: int,
                      max_points: int = Query(800, ge=100, le=3000)) -> dict[str, Any]:
        race = state.race(race_id)
        trace = state.telemetry.lap_trace(race, driver, lap, max_points)
        return {"data": trace, "meta": state.meta(source="local-telemetry")}

    # ------------------------------------------------------------------ pipeline
    def run_items() -> tuple[list[dict[str, Any]], str, float]:
        if settings.mode == "demo":
            status_file = settings.demo_lake / "_status" / "pipeline_runs.json"
            if not status_file.is_file():
                raise ApiError(503, "demo_lake_missing", "Demo pipeline status not found.")
            items = list(json.loads(status_file.read_text(encoding="utf-8")).values())
            return items, "local-demo", 0.0
        if state.aws_error:
            raise state.aws_error
        items, age = state.ops.runs()
        return items, "aws-dynamodb", age

    @app.get("/api/pipeline/status", tags=["pipeline"], summary="Per-dataset processing status (DynamoDB)")
    def pipeline_status(status: str | None = Query(None, pattern="^(SUCCEEDED|FAILED|REJECTED|IN_PROGRESS)$"),
                        limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        items, source, age = run_items()
        counts: dict[str, int] = {}
        for item in items:
            counts[item.get("status", "UNKNOWN")] = counts.get(item.get("status", "UNKNOWN"), 0) + 1
        filtered = [i for i in items if not status or i.get("status") == status]
        runs = [RunStatus.model_validate({**i, "input_fingerprint": (i.get("input_fingerprint") or "")[:16],
                                          "errors": [mask(str(e)) for e in i.get("errors") or []],
                                          "quality_warnings": i.get("quality_warnings") or []}).model_dump()
                for i in filtered]
        data, info = page(runs, limit, offset)
        durations = sorted(i["duration_ms"] for i in items if isinstance(i.get("duration_ms"), (int, float)))
        summary = {"counts": counts, "datasets": len(items),
                   "latest_update": max((i.get("updated_at") or "" for i in items), default=None),
                   "duration_ms": {"min": durations[0], "median": durations[len(durations) // 2],
                                   "max": durations[-1]} if durations else None,
                   "with_warnings": sum(1 for i in items if i.get("quality_warnings"))}
        return {"data": {"summary": summary, "runs": data},
                "meta": state.meta(source=source, cache_age_s=round(age, 1), **info)}

    @app.get("/api/pipeline/operations", tags=["pipeline"],
             summary="Lambda config + 24h metrics, DLQ depth, alarms, alert subscription (read-only)")
    def pipeline_operations() -> dict[str, Any]:
        if settings.mode == "demo":
            raise ApiError(503, "aws_not_used_in_demo", "Operations data requires cloud mode (AWS credentials).")
        if state.aws_error:
            raise state.aws_error
        data, age = state.ops.operations()
        return {"data": data, "meta": state.meta(source="aws-ops", cache_age_s=round(age, 1))}

    # ------------------------------------------------------------------ datasets
    def dataset_files(name: str) -> list[tuple[str, dict[str, Any]]]:
        if name == "laps":
            prefix, suffix = f"processed/{season}/", "/laps_clean.csv"
        else:
            prefix, suffix = f"curated/{season}/{name}/", "/data.csv"
        if settings.mode == "cloud" and state.mirror:
            objects = state.mirror.index().get("objects", {})
            return [(k, v) for k, v in sorted(objects.items()) if k.startswith(prefix) and k.endswith(suffix)]
        files = sorted((settings.lake_root / prefix).glob("**/*.csv"))
        return [(p.relative_to(settings.lake_root).as_posix(),
                 {"size": p.stat().st_size,
                  "last_modified": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()})
                for p in files if p.as_posix().endswith(suffix)]

    @app.get("/api/datasets", response_model=Envelope[list[DatasetInfo]], tags=["datasets"],
             summary="Catalog of curated/processed datasets with schema, size, freshness, row counts")
    def datasets(search: str | None = Query(None, max_length=40)) -> dict[str, Any]:
        state.ensure_data()
        try:
            runs, _, _ = run_items()
            failed = [r["dataset_id"] for r in runs if r.get("status") not in {"SUCCEEDED"}]
            run_note = (f"{sum(1 for r in runs if r.get('status') == 'SUCCEEDED')}/{len(runs)} race datasets "
                        f"SUCCEEDED" + (f"; not succeeded: {failed}" if failed else ""))
        except ApiError as error:
            run_note = f"status unavailable ({error.code})"
        result = []
        for name in [*CURATED_SCHEMAS, "driving_style", "laps"]:
            description, producer = DATASET_DOCS[name]
            if search and search.lower() not in f"{name} {description}".lower():
                continue
            files = dataset_files(name)
            view = name
            rows = state.queries.scalar(f"SELECT COUNT(*) FROM {view}") if files else 0
            partitions = sorted({k.split("race_id=")[-1].split("/")[0] if "race_id=" in k else k.split("/")[2]
                                 for k, _ in files})
            result.append({
                "name": name, "zone": "processed" if name == "laps" else "curated",
                "description": description, "grain": DATASET_GRAIN[name],
                "columns": state.queries.dataset_columns(name), "partitions": partitions,
                "objects": len(files), "bytes": sum(v["size"] for _, v in files), "rows": rows,
                "last_modified": max((v["last_modified"] for _, v in files), default=None),
                "produced_by": producer,
                "validation": ("schema + grain validated before publish by the local telemetry job"
                               if name == "driving_style" else
                               f"schema + grain validated before publish; {run_note}"),
            })
        return {"data": result, "meta": state.meta(total=len(result))}

    @app.get("/api/datasets/{name}/preview", tags=["datasets"], summary="Paginated rows of one dataset")
    def dataset_preview(name: str, race_id: str | None = Query(None, pattern="^[a-z0-9_]{2,40}$"),
                        driver: str | None = Query(None, pattern="^[A-Z]{3}$"),
                        limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        if name not in DATASET_DOCS:
            raise ApiError(404, "dataset_not_found", f"Unknown dataset '{name}'.")
        where, params = [], []
        if race_id:
            where.append("race_id = ?")
            params.append(race_id)
        if driver:
            where.append("driver = ?")
            params.append(driver)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        total = q(f"SELECT COUNT(*) AS n FROM {name}{clause}", params)[0]["n"]  # name is allow-listed above
        order = ", ".join(DATASET_GRAIN[name])
        rows = q(f"SELECT * FROM {name}{clause} ORDER BY {order} LIMIT ? OFFSET ?", [*params, limit, offset])
        return {"data": {"columns": state.queries.dataset_columns(name), "rows": rows},
                "meta": state.meta(total=total, limit=limit, offset=offset)}

    return app

