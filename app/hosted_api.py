"""Hosted APEX API: AWS Lambda function URL handler (behind CloudFront only).

Serves only what cannot be static: season availability, job submission and
monitoring, pipeline status and operations. All analytics reads are pre-published
JSON (app/publish.py). Standard library + boto3 only, so the package stays tiny.

Access path: browser -> CloudFront (/api/*) -> function URL with AuthType AWS_IAM.
CloudFront signs origin requests with origin access control; a direct call to the
function URL without SigV4 credentials is rejected by Lambda.

Job submission requires the operator token (header ``X-Apex-Operator-Token``);
only its SHA-256 is configured on the function. Reads are anonymous and bounded.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

from app.apex_api.errors import ApiError, from_aws, mask
from etl.aws import client
from etl.jobs import JobError, JobStore, SeasonPolicy, public_job, valid_job_id
from etl.observability import configure_logging

configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("f1cap.api")

VERSION = "2.0.0"
MAX_BODY_BYTES = 2048
TOKEN_HEADER = "x-apex-operator-token"
# Measured: ~45-60 s per race with telemetry on a laptop; Lambda arm64 assumed up to ~1.5x.
EST_SECONDS_PER_RACE = 90
_JOB_PATH = re.compile(r"^/api/jobs/(?P<job>[0-9a-f-]{20,40})(?P<retry>/retry)?$")
RUN_FIELDS = ("dataset_id", "status", "attempts", "rows_in", "rows_rejected", "duration_ms", "objects_written",
              "started_at", "finished_at", "updated_at")

_state: dict[str, Any] = {}


def _settings() -> SimpleNamespace:
    env = os.environ
    return SimpleNamespace(
        region=env.get("AWS_REGION", "us-east-1"), status_table=env["STATUS_TABLE"],
        etl_function=env["ETL_FUNCTION"], dlq=env["ETL_DLQ"], alerts_topic=env["ALERTS_TOPIC"],
        alarm_prefix=env.get("ALARM_PREFIX", "f1cap"), worker_function=env["WORKER_FUNCTION"],
        job_queue=env["JOB_QUEUE"], job_dlq=env["JOB_DLQ"], job_queue_url=env["JOB_QUEUE_URL"],
        status_ttl_s=int(env.get("STATUS_TTL_S", "30")), ops_ttl_s=int(env.get("OPS_TTL_S", "60")),
        worker_concurrency=int(env.get("WORKER_CONCURRENCY", "2")),
    )


def _policy() -> SeasonPolicy:
    env = os.environ
    return SeasonPolicy(
        min_season=int(env["MIN_SEASON"]), max_season=int(env["MAX_SEASON"]),
        protected=frozenset(int(s) for s in env.get("PROTECTED_SEASONS", "").split(",") if s),
        pipeline_version=env.get("PIPELINE_VERSION", ""), max_jobs_per_day=int(env.get("MAX_JOBS_PER_DAY", "3")),
        max_job_runtime_s=int(env.get("MAX_JOB_RUNTIME_S", "5400")),
        heartbeat_stale_s=int(env.get("HEARTBEAT_STALE_S", "900")),
    )


def _init(context: Any) -> dict[str, Any]:
    if not _state:
        from app.apex_api.cloud_ops import CloudOps
        from etl.aws import enable_sdk_retries

        enable_sdk_retries()
        settings = _settings()
        arn = getattr(context, "invoked_function_arn", "") or ""
        account = arn.split(":")[4] if arn.count(":") >= 5 else ""
        _state.update(settings=settings, policy=_policy(), account=account,
                      jobs=JobStore(settings.status_table, client("dynamodb"), _policy()),
                      ops=CloudOps(lambda name: client(name, settings.region), settings, account))
    return _state


# ---------------------------------------------------------------------- responses
# Same headers the CloudFront response-headers policy adds in cloudfront mode.
SECURITY_HEADERS = {
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
    "content-security-policy": ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
                                "form-action 'self'"),
}


def _response(status: int, body: Any, cache: str = "no-store") -> dict[str, Any]:
    return {"statusCode": status, "headers": {**SECURITY_HEADERS, "content-type": "application/json",
                                              "cache-control": cache},
            "body": json.dumps(body, default=str)}


# ---------------------------------------------------------------------- interim static serving
# EDGE_MODE=lambda-url: CloudFront is not available yet (account verification), so
# this function serves the site from the private site bucket. The allow-list is the
# same as the CloudFront router function: nothing else in the bucket is reachable.
_STATIC_DATA = re.compile(r"^/data/v1/\d{4}/[A-Za-z0-9_\-/]{1,120}\.json$")
_STATIC_ASSET = re.compile(r"^/(assets/[A-Za-z0-9_.\-]{1,120}|index\.html|robots\.txt)$")
_TEXT_TYPES = ("text/", "application/json", "application/javascript", "image/svg+xml")
MAX_STATIC_BYTES = 4 * 1024 * 1024  # function URL responses are capped at 6 MB (base64 adds a third)


def serve_static(event: dict[str, Any], method: str, path: str, headers: dict[str, str]) -> dict[str, Any]:
    import gzip

    from botocore.exceptions import ClientError

    if method not in {"GET", "HEAD"}:
        raise ApiError(405, "method_not_allowed", "Method not allowed")
    if len(path) > 200 or ".." in path:
        raise ApiError(404, "not_found", "Not found")
    if _STATIC_DATA.match(path) or _STATIC_ASSET.match(path):
        key = path.lstrip("/")
    elif "." not in path:
        key = "index.html"  # client-side routes (SPA fallback)
    else:
        raise ApiError(404, "not_found", "Not found")
    kwargs: dict[str, Any] = {"Bucket": os.environ["SITE_BUCKET"], "Key": key}
    if headers.get("if-none-match"):
        kwargs["IfNoneMatch"] = headers["if-none-match"]
    try:
        obj = client("s3").get_object(**kwargs)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if code in {"304", "NotModified"} or status == 304:
            return {"statusCode": 304, "headers": {**SECURITY_HEADERS, "etag": headers["if-none-match"]}, "body": ""}
        if code in {"NoSuchKey", "404", "AccessDenied"}:
            raise ApiError(404, "not_published" if key.startswith("data/") else "not_found",
                           "Not published for this season." if key.startswith("data/") else "Not found") from None
        raise
    body = obj["Body"].read()
    if len(body) > MAX_STATIC_BYTES:
        raise ApiError(500, "object_too_large", "Static object exceeds the function URL response limit")
    content_type = obj.get("ContentType", "application/octet-stream")
    out_headers = {**SECURITY_HEADERS, "content-type": content_type,
                   "cache-control": obj.get("CacheControl", "no-cache"), "etag": obj.get("ETag", "")}
    if content_type.startswith(_TEXT_TYPES) and len(body) > 1024 and "gzip" in headers.get("accept-encoding", ""):
        body = gzip.compress(body, compresslevel=6, mtime=0)
        out_headers["content-encoding"] = "gzip"
        out_headers["vary"] = "accept-encoding"
    return {"statusCode": 200, "headers": out_headers, "isBase64Encoded": True,
            "body": "" if method == "HEAD" else base64.b64encode(body).decode("ascii")}


def _error(error: ApiError | JobError) -> dict[str, Any]:
    body = {"error": "request_failed", "code": error.code, "message": mask(error.message)}
    details = getattr(error, "details", None)
    if details:
        body["details"] = details
    return _response(error.status, body)


def _meta(source: str, **extra: Any) -> dict[str, Any]:
    from datetime import datetime, timezone
    return {"source": source, "verified": True, "mode": "hosted",
            "generated_at": datetime.now(timezone.utc).isoformat(), **extra}


# ---------------------------------------------------------------------- auth + input
def _authorized(headers: dict[str, str]) -> None:
    expected = os.environ.get("OPERATOR_TOKEN_SHA256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ApiError(503, "jobs_disabled", "Season processing is disabled: no operator token is configured.")
    supplied = headers.get(TOKEN_HEADER, "")
    if not supplied or len(supplied) > 200:
        raise ApiError(401, "operator_token_required", "An operator token is required to start processing.")
    digest = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(digest, expected):
        raise ApiError(403, "operator_token_invalid", "The operator token is not valid.")


def _json_body(event: dict[str, Any], allowed: dict[str, type]) -> dict[str, Any]:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8", errors="strict")
    if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
        raise ApiError(413, "body_too_large", f"request body exceeds {MAX_BODY_BYTES} bytes")
    try:
        body = json.loads(raw or "{}")
    except json.JSONDecodeError:
        raise ApiError(400, "invalid_json", "request body must be JSON") from None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_json", "request body must be a JSON object")
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise ApiError(400, "unknown_fields", f"unknown fields: {unknown}")
    for name, kind in allowed.items():
        if name in body and (not isinstance(body[name], kind) or (kind is int and isinstance(body[name], bool))):
            raise ApiError(400, "invalid_field", f"field '{name}' must be {kind.__name__}")
    return body


def _int_param(query: dict[str, list[str]], name: str, default: int, low: int, high: int) -> int:
    value = query.get(name, [str(default)])[0]
    if not re.fullmatch(r"\d{1,6}", value) or not low <= int(value) <= high:
        raise ApiError(400, "invalid_parameter", f"{name} must be an integer in [{low}, {high}]")
    return int(value)


# ---------------------------------------------------------------------- handlers
def health(state: dict[str, Any]) -> dict[str, Any]:
    s = state["settings"]
    return {"status": "ok", "api": "apex-hosted", "version": VERSION, "mode": "hosted", "data_source": "aws-s3",
            "aws": {"mode": "hosted", "region": s.region, "authenticated": True,
                    "account": mask(state["account"]) if state["account"] else None, "error": None},
            "telemetry": {"available": True, "source": "published lap traces (fastest lap per driver per race)"},
            "jobs": {"enabled": bool(os.environ.get("OPERATOR_TOKEN_SHA256")),
                     "worker_concurrency": s.worker_concurrency}}


def seasons(state: dict[str, Any]) -> dict[str, Any]:
    jobs: JobStore = state["jobs"]
    policy: SeasonPolicy = state["policy"]
    recovered = _recover(jobs)
    registry = jobs.list_seasons()
    lock = jobs.get_lock()
    items = []
    for season in policy.supported():
        entry = registry.get(season, {})
        status = entry.get("status", "NOT_PROCESSED")
        items.append({
            "season": season, "status": status, "data_status": entry.get("data_status", "NOT_PROCESSED"),
            "protected": season in policy.protected, "published": bool(entry.get("published")),
            "races_available": entry.get("races_available"), "races_expected": entry.get("races_expected"),
            "active_job_id": entry.get("active_job_id"), "last_job_id": entry.get("last_job_id"),
            "last_job_status": entry.get("last_job_status"), "last_requested_at": entry.get("last_requested_at"),
            "last_started_at": entry.get("last_started_at"), "last_completed_at": entry.get("last_completed_at"),
            "validation_summary": entry.get("validation_summary"), "error_summary": entry.get("error_summary") or [],
            "retry_count": entry.get("retry_count", 0), "pipeline_version": entry.get("pipeline_version"),
            "note": entry.get("note"),
        })
    return {"data": {
        "seasons": items,
        "policy": {"min_season": policy.min_season, "max_season": policy.max_season,
                   "protected": sorted(policy.protected), "max_jobs_per_day": policy.max_jobs_per_day,
                   "max_job_runtime_s": policy.max_job_runtime_s,
                   "worker_concurrency": state["settings"].worker_concurrency,
                   "jobs_enabled": bool(os.environ.get("OPERATOR_TOKEN_SHA256")),
                   "estimate": {"races_per_season": "20-24", "seconds_per_race": EST_SECONDS_PER_RACE,
                                "basis": "measured locally: 15 s per race without telemetry, ~45-60 s with it"}},
        "active_job": {"job_id": lock.get("job_id"), "season": lock.get("season")} if lock else None,
        "recovered": recovered,
    }, "meta": _meta("aws-dynamodb")}


def _set_worker_trigger(enabled: bool) -> None:
    """The worker's SQS trigger runs only while a job exists (no idle polling, no idle compute)."""
    uuid = os.environ.get("WORKER_EVENT_SOURCE_UUID")
    if uuid:
        client("lambda").update_event_source_mapping(UUID=uuid, Enabled=enabled)


def _recover(jobs: JobStore) -> list[str]:
    actions = jobs.recover_stale()
    if actions and jobs.get_lock() is None:
        try:
            _set_worker_trigger(False)
        except Exception:  # noqa: BLE001 - best effort; the worker also disables it when idle
            logger.warning("could not disable the worker trigger after recovery")
    return actions


def _start_job(state: dict[str, Any], body: dict[str, Any], retry_of: str | None = None) -> dict[str, Any]:
    jobs: JobStore = state["jobs"]
    if retry_of:
        job = jobs.retry_job(retry_of)
    else:
        if "season" not in body:
            raise ApiError(400, "invalid_season", "season is required")
        job = jobs.create_job(body["season"], reprocess=bool(body.get("reprocess", False)),
                              include_telemetry=bool(body.get("include_telemetry", True)))
    try:
        client("sqs").send_message(QueueUrl=state["settings"].job_queue_url,
                                   MessageBody=json.dumps({"type": "plan", "job_id": job["job_id"]}))
        _set_worker_trigger(True)
    except Exception as exc:  # noqa: BLE001 - the job must not stay QUEUED with nothing to run it
        jobs.fail_job(job["job_id"], f"could not start the job: {type(exc).__name__}")
        raise from_aws(exc, "start season worker") from exc
    logger.info("job submitted", extra={"job_id": job["job_id"], "season": job["season"], "retry_of": retry_of})
    return {"data": public_job(job), "meta": _meta("aws-dynamodb")}


def pipeline_status(state: dict[str, Any], query: dict[str, list[str]]) -> dict[str, Any]:
    status = query.get("status", [None])[0]
    if status not in {None, "SUCCEEDED", "FAILED", "REJECTED", "IN_PROGRESS"}:
        raise ApiError(400, "invalid_parameter", "status must be SUCCEEDED, FAILED, REJECTED or IN_PROGRESS")
    limit = _int_param(query, "limit", 50, 1, 500)
    offset = _int_param(query, "offset", 0, 0, 100000)
    items, age = state["ops"].runs()
    counts: dict[str, int] = {}
    for item in items:
        counts[item.get("status", "UNKNOWN")] = counts.get(item.get("status", "UNKNOWN"), 0) + 1
    runs = [{**{k: i.get(k) for k in RUN_FIELDS}, "input_fingerprint": (i.get("input_fingerprint") or "")[:16],
             "errors": [mask(str(e)) for e in i.get("errors") or []],
             "quality_warnings": i.get("quality_warnings") or [], "stats": i.get("stats") or {}}
            for i in items if not status or i.get("status") == status]
    durations = sorted(i["duration_ms"] for i in items if isinstance(i.get("duration_ms"), (int, float)))
    summary = {"counts": counts, "datasets": len(items),
               "latest_update": max((i.get("updated_at") or "" for i in items), default=None),
               "duration_ms": {"min": durations[0], "median": durations[len(durations) // 2],
                               "max": durations[-1]} if durations else None,
               "with_warnings": sum(1 for i in items if i.get("quality_warnings"))}
    return {"data": {"summary": summary, "runs": runs[offset:offset + limit]},
            "meta": _meta("aws-dynamodb", cache_age_s=round(age, 1), total=len(runs), limit=limit, offset=offset)}


def route(event: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    http = event.get("requestContext", {}).get("http", {})
    method, path = http.get("method", "GET"), event.get("rawPath", "/")
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    query = parse_qs(event.get("rawQueryString") or "", keep_blank_values=False, max_num_fields=10)
    jobs: JobStore = state["jobs"]

    if not path.startswith("/api/"):
        if os.environ.get("EDGE_MODE") == "lambda-url":
            return serve_static(event, method, path, headers)
        raise ApiError(404, "not_found", "static content is served by CloudFront")
    if method == "GET" and path == "/api/health":
        return _response(200, health(state), "max-age=10")
    if method == "GET" and path == "/api/seasons":
        return _response(200, seasons(state))
    if method == "GET" and path == "/api/jobs":
        season = query.get("season", [None])[0]
        if season is not None:
            season = state["policy"].validate(int(season) if re.fullmatch(r"\d{4}", season) else season)
        limit = _int_param(query, "limit", 10, 1, 50)
        rows = [public_job(job) for job in jobs.list_jobs(season, limit)]
        return _response(200, {"data": rows, "meta": _meta("aws-dynamodb", total=len(rows))})
    if method == "POST" and path == "/api/jobs":
        _authorized(headers)
        body = _json_body(event, {"season": int, "reprocess": bool, "include_telemetry": bool})
        return _response(202, _start_job(state, body))
    match = _JOB_PATH.match(path)
    if match and valid_job_id(match["job"]):
        if method == "GET" and not match["retry"]:
            _recover(jobs)
            job = jobs.get_job(match["job"], consistent=False)
            if job is None:
                raise ApiError(404, "job_not_found", f"job {match['job']} not found")
            return _response(200, {"data": public_job(job), "meta": _meta("aws-dynamodb")})
        if method == "POST" and match["retry"]:
            _authorized(headers)
            _json_body(event, {})
            return _response(202, _start_job(state, {}, retry_of=match["job"]))
    if method == "GET" and path == "/api/pipeline/status":
        return _response(200, pipeline_status(state, query), "max-age=15")
    if method == "GET" and path == "/api/pipeline/operations":
        data, age = state["ops"].operations()
        return _response(200, {"data": data, "meta": _meta("aws-ops", cache_age_s=round(age, 1))}, "max-age=15")
    raise ApiError(404, "not_found", f"no route for {method} {path[:100]}")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    try:
        state = _init(context)
        return route(event, state)
    except (ApiError, JobError) as error:
        return _error(error)
    except Exception as exc:  # noqa: BLE001
        logger.exception("unhandled error")
        if type(exc).__module__.startswith("botocore"):
            return _error(from_aws(exc, "AWS call"))
        return _response(500, {"error": "request_failed", "code": "internal_error", "message": type(exc).__name__})
