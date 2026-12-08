"""Incremental local mirror of the S3 curated/processed zones.

One ListObjectsV2 pass per prefix compares ETags with a local index; only new or
changed objects are downloaded, and objects deleted in S3 are removed locally,
so the mirror stays faithful. Refreshes are rate-limited by a TTL, which keeps
AWS requests (and cost) to a handful per session.

Only allow-listed prefixes are mirrored: curated/<season>/ plus the processed
laps, run markers and rejection reports. Raw inputs are never downloaded.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.apex_api.errors import ApiError, from_aws

logger = logging.getLogger(__name__)

INDEX_NAME = "_apex_index.json"
DOWNLOAD_WORKERS = 8


def allowed(key: str, season: int) -> bool:
    if key.startswith(f"curated/{season}/"):
        return key.endswith(".csv")
    if key.startswith(f"processed/{season}/"):
        return (key.endswith(("/laps_clean.csv", "/_SUCCESS.json")) or "/_rejections/" in key
                or key == f"processed/{season}/_calendar.csv")
    return False


@dataclass
class SyncReport:
    listed: int = 0
    downloaded: int = 0
    removed: int = 0
    synced_at: str = ""
    duration_ms: int = 0
    error: str | None = None
    keys_changed: list[str] = field(default_factory=list)


class S3Mirror:
    def __init__(self, s3_client, bucket: str, cache_dir: Path, season: int, ttl_s: int):
        self.s3 = s3_client
        self.bucket = bucket
        self.cache_dir = Path(cache_dir)
        self.season = season
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._index_path = self.cache_dir / INDEX_NAME
        self.last_report: SyncReport | None = None

    # -- index -------------------------------------------------------------
    def index(self) -> dict[str, Any]:
        if self._index_path.is_file():
            return json.loads(self._index_path.read_text(encoding="utf-8"))
        return {"objects": {}, "synced_at": None, "synced_epoch": 0}

    def _save_index(self, index: dict[str, Any]) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self._index_path)

    def age_s(self) -> float | None:
        epoch = self.index().get("synced_epoch") or 0
        return None if not epoch else time.time() - epoch

    def _download(self, key: str) -> str:
        body = self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        local = self.cache_dir / key
        local.parent.mkdir(parents=True, exist_ok=True)
        tmp = local.with_suffix(local.suffix + ".tmp")
        tmp.write_bytes(body)
        tmp.replace(local)
        return key

    # -- sync --------------------------------------------------------------
    def refresh(self, force: bool = False) -> SyncReport:
        with self._lock:
            age = self.age_s()
            if not force and age is not None and age < self.ttl_s:
                return self.last_report or SyncReport(synced_at=self.index().get("synced_at") or "")
            started = time.monotonic()
            index = self.index()
            known: dict[str, Any] = index.get("objects", {})
            report = SyncReport()
            try:
                listed: dict[str, Any] = {}
                paginator = self.s3.get_paginator("list_objects_v2")
                for prefix in (f"curated/{self.season}/", f"processed/{self.season}/"):
                    for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                        for obj in page.get("Contents", []):
                            if allowed(obj["Key"], self.season):
                                listed[obj["Key"]] = {
                                    "etag": obj["ETag"].strip('"'), "size": obj["Size"],
                                    "last_modified": obj["LastModified"].astimezone(timezone.utc).isoformat(),
                                }
                report.listed = len(listed)
                stale = [key for key, meta in listed.items()
                         if known.get(key, {}).get("etag") != meta["etag"] or not (self.cache_dir / key).is_file()]
                # boto3 clients are thread-safe; the client has bounded SDK retries (standard mode).
                with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
                    for key in pool.map(self._download, stale):
                        report.downloaded += 1
                        report.keys_changed.append(key)
                for key in set(known) - set(listed):
                    (self.cache_dir / key).unlink(missing_ok=True)
                    report.removed += 1
                    report.keys_changed.append(key)
            except ApiError:
                raise
            except Exception as exc:  # noqa: BLE001 - translated, logged, surfaced
                error = from_aws(exc, "S3 sync")
                report.error = error.message
                self.last_report = report
                logger.warning("mirror refresh failed: %s", error.message)
                raise error from exc
            now = datetime.now(timezone.utc)
            report.synced_at = now.isoformat()
            report.duration_ms = int((time.monotonic() - started) * 1000)
            self._save_index({"objects": listed, "synced_at": report.synced_at, "synced_epoch": now.timestamp(),
                              "bucket_masked": True})
            self.last_report = report
            logger.info("mirror refreshed: listed=%d downloaded=%d removed=%d in %dms",
                        report.listed, report.downloaded, report.removed, report.duration_ms)
            return report
