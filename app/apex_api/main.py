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
from app.apex_api.service import DATASET_DOCS, RACE_QUERIES, AnalyticsService  # noqa: E402
from app.apex_api.settings import Settings, load_settings  # noqa: E402
from app.apex_api.telemetry import TelemetryService  # noqa: E402
from etl.schemas import CURATED_GRAIN, SESSION_RESULTS_GRAIN  # noqa: E402

logger = logging.getLogger("apex.api")

DATASET_GRAIN = {**{k: list(v) for k, v in CURATED_GRAIN.items()},
                 "driving_style": ["season", "round", "race_id", "driver"],
                 "session_results": list(SESSION_RESULTS_GRAIN),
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
        self.service = AnalyticsService(self.q, self.calendar, settings.season, settings.lake_root)
        if settings.mode == "cloud":
            self._init_aws()

    def q(self, sql: str, params: list | None = None) -> list[dict[str, Any]]:
        self.ensure_data()
        return self.queries.query(sql, params)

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
        return self.service.race(race_id)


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

    svc = state.service

    def check_season(value: int) -> None:
        if value != season:
            raise ApiError(404, "season_not_available",
                           f"The local API serves season {season} only; other seasons are served by hosted APEX.")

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

    @app.get("/api/seasons", tags=["system"], summary="Seasons served by this local API (processing is hosted-only)")
    def seasons() -> dict[str, Any]:
        entry = {"season": season, "status": "AVAILABLE", "data_status": "AVAILABLE", "protected": True,
                 "published": False, "races_available": None, "races_expected": len(state.calendar),
                 "active_job_id": None, "last_job_id": None, "last_job_status": None, "last_requested_at": None,
                 "last_started_at": None, "last_completed_at": None, "validation_summary": None,
                 "error_summary": [], "retry_count": 0, "pipeline_version": None,
                 "note": "local API: one season; other seasons are processed and served by hosted APEX"}
        return {"data": {"seasons": [entry], "active_job": None, "policy": {
            "min_season": season, "max_season": season, "protected": [season], "max_jobs_per_day": 0,
            "max_job_runtime_s": 0, "worker_concurrency": 0, "jobs_enabled": False,
            "estimate": {"races_per_season": "-", "seconds_per_race": 0, "basis": "processing is hosted-only"}}},
                "meta": state.meta(source="aws-s3" if settings.mode == "cloud" else "local-demo")}

    @app.post("/api/refresh", tags=["system"], summary="Force a refresh of the local S3 mirror")
    def refresh() -> dict[str, Any]:
        state.ensure_data(force=True)
        report = state.mirror.last_report if state.mirror else None
        return {"data": report.__dict__ if report else None, "meta": state.meta()}

    # ------------------------------------------------------------------ season
    @app.get("/api/season/{season_id}/summary", response_model=Envelope[SeasonSummary], tags=["season"])
    def season_summary(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        return {"data": svc.summary(), "meta": state.meta()}

    @app.get("/api/season/{season_id}/standings", tags=["season"], summary="Driver and constructor standings")
    def standings(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        return {"data": svc.standings(), "meta": state.meta()}

    @app.get("/api/season/{season_id}/progression", tags=["season"], summary="Cumulative points by round")
    def progression(season_id: int, top: int = Query(5, ge=1, le=25)) -> dict[str, Any]:
        check_season(season_id)
        rows = svc.progression(top)
        return {"data": rows, "meta": state.meta(total=len(rows))}

    @app.get("/api/season/{season_id}/pace", tags=["season"], summary="Season pace & consistency per driver")
    def season_pace(season_id: int, min_races: int = Query(5, ge=1, le=24)) -> dict[str, Any]:
        check_season(season_id)
        rows = svc.season_pace(min_races)
        return {"data": rows, "meta": state.meta(total=len(rows))}

    @app.get("/api/season/{season_id}/tyres", tags=["season"], summary="Degradation by compound + team pit lane")
    def season_tyres(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        return {"data": svc.tyres(), "meta": state.meta()}

    @app.get("/api/season/{season_id}/driving-style", tags=["season"], summary="Telemetry-derived style per driver")
    def season_style(season_id: int) -> dict[str, Any]:
        check_season(season_id)
        rows = svc.driving_style()
        return {"data": rows, "meta": state.meta(total=len(rows))}

    # ------------------------------------------------------------------ races
    @app.get("/api/races", response_model=Envelope[list[RaceListItem]], tags=["races"])
    def races() -> dict[str, Any]:
        items = svc.races()
        return {"data": items, "meta": state.meta(total=len(items))}

    def make_race_route(kind: str, sql: str) -> None:
        @app.get(f"/api/races/{{race_id}}/{kind}", tags=["races"], name=f"race_{kind.replace('-', '_')}",
                 summary=f"Per-race {kind.replace('-', ' ')}")
        def route(race_id: str) -> dict[str, Any]:
            rows = svc.race_dataset(race_id, kind)
            return {"data": rows, "meta": state.meta(total=len(rows))}

    for kind, sql in RACE_QUERIES.items():
        make_race_route(kind, sql)

    @app.get("/api/races/{race_id}/laps", tags=["races"], summary="Lap-by-lap times (processed zone)")
    def race_laps(race_id: str, driver: str | None = Query(None, pattern="^[A-Z]{3}$"),
                  limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        rows = svc.race_laps(race_id, driver)
        data, info = page(rows, limit, offset)
        return {"data": data, "meta": state.meta(**info)}

    # ------------------------------------------------------------------ telemetry
    @app.get("/api/telemetry/{race_id}/drivers", tags=["telemetry"], summary="Drivers with local telemetry")
    def telemetry_drivers(race_id: str) -> dict[str, Any]:
        race = state.race(race_id)
        drivers = state.telemetry.drivers(race)
        teams = svc.teams(race.race_id)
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
        result = svc.dataset_catalog(dataset_files, state.queries.dataset_columns, DATASET_GRAIN, run_note, search)
        return {"data": result, "meta": state.meta(total=len(result))}

    @app.get("/api/datasets/{name}/preview", tags=["datasets"], summary="Paginated rows of one dataset")
    def dataset_preview(name: str, race_id: str | None = Query(None, pattern="^[a-z0-9_]{2,40}$"),
                        driver: str | None = Query(None, pattern="^[A-Z]{3}$"),
                        limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        if name not in DATASET_DOCS:
            raise ApiError(404, "dataset_not_found", f"Unknown dataset '{name}'.")
        state.ensure_data()
        rows, total = svc.dataset_preview(name, DATASET_GRAIN[name], race_id, driver, limit, offset)
        return {"data": {"columns": state.queries.dataset_columns(name), "rows": rows},
                "meta": state.meta(total=total, limit=limit, offset=offset)}

    return app

