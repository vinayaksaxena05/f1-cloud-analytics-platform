"""AWS Lambda entry point for the season worker (SQS event source, batch size 1).

Outside the VPC on purpose: FastF1 needs internet egress, and a Lambda outside a
VPC has it at no charge (a NAT gateway would cost ~USD 33/month). The function
has no inbound path; it is invoked only by its SQS event-source mapping, whose
maximum concurrency (2) bounds parallel downloads, memory and cost.

Messages are JSON objects created by the API or by this worker:
    {"type": "plan", "job_id": "..."} | {"type": "race", "job_id": "...", "race_id": "..."}
    | {"type": "finalize", "job_id": "..."}
Each message is acted on only after its job record is re-read from DynamoDB.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from etl.aws import client
from etl.observability import configure_logging

configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("f1cap.worker")

_worker = None


def _policy():
    from etl.jobs import SeasonPolicy

    return SeasonPolicy(
        min_season=int(os.environ["MIN_SEASON"]), max_season=int(os.environ["MAX_SEASON"]),
        protected=frozenset(int(s) for s in os.environ.get("PROTECTED_SEASONS", "").split(",") if s),
        pipeline_version=os.environ.get("PIPELINE_VERSION", ""),
        max_job_runtime_s=int(os.environ.get("MAX_JOB_RUNTIME_S", "5400")),
        heartbeat_stale_s=int(os.environ.get("HEARTBEAT_STALE_S", "900")),
    )


def build_worker():
    from app.publish import publish_from_lake
    from app.season_worker import SeasonWorker, WorkerSettings
    from etl.extract import FastF1Source
    from etl.jobs import JobStore, scan_race_runs
    from etl.status import DynamoStatusStore
    from etl.storage import S3Storage

    bucket, site_bucket = os.environ["DATA_BUCKET"], os.environ["SITE_BUCKET"]
    table, queue_url = os.environ["STATUS_TABLE"], os.environ["JOB_QUEUE_URL"]
    s3, ddb, sqs, lam = client("s3"), client("dynamodb"), client("sqs"), client("lambda")
    lake_storage, site = S3Storage(bucket, s3), S3Storage(site_bucket, s3)
    tmp = Path(tempfile.gettempdir())
    backends = tuple(b for b in os.environ.get("SCHEDULE_BACKENDS", "").split(",") if b)

    def enqueue(messages: list[dict[str, Any]]) -> None:
        for start in range(0, len(messages), 10):
            batch = messages[start:start + 10]
            response = sqs.send_message_batch(QueueUrl=queue_url, Entries=[
                {"Id": str(i), "MessageBody": json.dumps(m)} for i, m in enumerate(batch)])
            if response.get("Failed"):
                raise RuntimeError(f"could not enqueue {len(response['Failed'])} race message(s)")

    def invoke_etl(manifest_key: str) -> None:
        lam.invoke(FunctionName=os.environ["ETL_FUNCTION"], InvocationType="Event",
                   Payload=json.dumps({"manifest_keys": [manifest_key]}).encode())

    def finalizer(job: dict[str, Any]) -> dict[str, Any]:
        return publish_from_lake(int(job["season"]), s3, bucket, lake_storage, site, scan_race_runs(ddb, table),
                                 tmp / "f1cap-publish", os.environ.get("PIPELINE_VERSION", ""))

    def stop_trigger() -> None:
        mappings = lam.list_event_source_mappings(FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"])
        for mapping in mappings["EventSourceMappings"]:
            if mapping["State"] in {"Enabled", "Enabling", "Updating"}:
                lam.update_event_source_mapping(UUID=mapping["UUID"], Enabled=False)
                logger.info("worker trigger disabled (no active job)")

    def source():
        return FastF1Source(tmp / "fastf1-cache", **({"backends": backends} if backends else {}))

    return SeasonWorker(
        JobStore(table, ddb, _policy()), lake_storage, DynamoStatusStore(table, ddb), source, enqueue, invoke_etl,
        finalizer, WorkerSettings(race_attempts=int(os.environ.get("RACE_ATTEMPTS", "3")),
                                  pipeline_version=os.environ.get("PIPELINE_VERSION", "")), on_idle=stop_trigger)


def selftest() -> dict[str, Any]:
    """Prove the Linux package works in Lambda: imports and one DuckDB query. No network, no writes.
    Reachable only by a direct lambda:InvokeFunction (operator IAM), never through SQS or CloudFront."""
    import shutil as _shutil

    import duckdb
    import fastf1
    import pandas
    import scipy

    from app.publish import StaticPublisher  # noqa: F401 - import check for the publish path

    tmp = tempfile.gettempdir()
    return {"selftest": "ok", "fastf1": fastf1.__version__, "pandas": pandas.__version__,
            "scipy": scipy.__version__, "duckdb": duckdb.__version__,
            "duckdb_query": duckdb.sql("SELECT 40 + 2 AS answer").fetchone()[0],
            "tmp_free_mb": _shutil.disk_usage(tmp).free // 1048576}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    global _worker
    if event.get("selftest") is True and "Records" not in event:
        return selftest()
    if _worker is None:
        _worker = build_worker()
    max_receives = int(os.environ.get("MAX_RECEIVE_COUNT", "3"))
    failures = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            message = json.loads(record["body"])
            if not isinstance(message, dict):
                raise ValueError("message body must be a JSON object")
        except (KeyError, ValueError) as exc:
            logger.error("malformed message dropped", extra={"message_id": message_id, "error": str(exc)})
            continue  # never retry a message that can't be parsed
        receives = int(record.get("attributes", {}).get("ApproximateReceiveCount", "1"))
        try:
            result = _worker.handle(message, final_delivery=receives >= max_receives)
            logger.info("message handled", extra={"message_id": message_id, "type": message.get("type"),
                                                  "result": result, "receive_count": receives})
        except Exception:  # noqa: BLE001 - reported to SQS for redelivery (bounded by maxReceiveCount)
            logger.exception("message failed; will be redelivered", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
