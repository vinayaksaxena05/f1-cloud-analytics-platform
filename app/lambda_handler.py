"""AWS Lambda entry point for the race ETL.

Triggered by S3 ``ObjectCreated`` events filtered to ``raw/`` + ``_manifest.json``.
Also accepts a direct payload ``{"manifest_keys": [...]}`` for replay/backfill
(see scripts/replay_dlq.py).

Recursion safety (defence in depth):
 1. the S3 notification only matches raw/*/_manifest.json
 2. this handler ignores any key that is not a raw manifest
 3. the function's IAM role cannot write under raw/ at all
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import unquote_plus

from etl import lake
from etl.aws import client
from etl.observability import configure_logging
from etl.pipeline import PipelineSettings, process_race
from etl.status import DynamoStatusStore
from etl.storage import S3Storage

configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("f1cap.lambda")


def _manifest_keys(event: dict[str, Any], bucket: str) -> list[str]:
    keys: list[str] = []
    for key in event.get("manifest_keys", []):
        keys.append(key)
    for record in event.get("Records", []):
        s3 = record.get("s3")
        if not s3:
            continue
        if s3.get("bucket", {}).get("name") != bucket:
            logger.warning("ignoring event for unexpected bucket", extra={"bucket": s3.get("bucket")})
            continue
        # S3 event keys are URL-encoded (spaces as '+', UTF-8 percent-escaped).
        keys.append(unquote_plus(s3["object"]["key"]))
    accepted = [key for key in keys if lake.parse_manifest_key(key)]
    ignored = sorted(set(keys) - set(accepted))
    if ignored:
        logger.warning("ignoring non-manifest keys", extra={"keys": ignored})
    return list(dict.fromkeys(accepted))  # de-duplicate, keep order


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    bucket = os.environ["DATA_BUCKET"]
    storage = S3Storage(bucket, client("s3"))
    status_store = DynamoStatusStore(os.environ["STATUS_TABLE"], client("dynamodb"))
    settings = PipelineSettings(
        max_raw_bytes=int(os.environ.get("MAX_RAW_MB", "20")) * 1024 * 1024,
        lease_s=int(os.environ.get("LEASE_S", "120")),
    )
    request_id = getattr(context, "aws_request_id", None)

    outcomes, failures = [], []
    for key in _manifest_keys(event, bucket):
        try:
            outcome = process_race(storage, status_store, key, settings, run_id=request_id and f"{request_id}:{key}")
            outcomes.append({"manifest_key": key, **outcome.as_dict()})
        except Exception as exc:  # recorded as FAILED inside process_race
            failures.append({"manifest_key": key, "error": repr(exc)})

    summary = {"processed": outcomes, "failed": failures}
    logger.info("invocation complete", extra={"succeeded": len(outcomes), "failed": len(failures)})
    if failures:
        # Raising makes Lambda retry the async event (max 2) and then route it to
        # the on-failure SQS destination. Already-succeeded keys are skipped on retry.
        raise RuntimeError(f"{len(failures)} dataset(s) failed: {failures}")
    return summary
