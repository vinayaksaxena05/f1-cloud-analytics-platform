"""Object storage abstraction with a local-filesystem and an S3 backend.

Both backends use the same object keys (``raw/2025/abu_dhabi/laps.csv``), so the
pipeline, tests and local fallback behave exactly like the cloud deployment.

Writes are content-addressed: ``put`` skips the write when an object with the
same SHA-256 already exists. Re-running a job therefore does not create new S3
object versions or touch timestamps.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Protocol

from etl.retry import with_retry

SHA256_METADATA_KEY = "sha256"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ObjectNotFound(Exception):
    pass


class Storage(Protocol):
    def get(self, key: str) -> bytes: ...
    def sha256_of(self, key: str) -> str | None: ...
    def put(self, key: str, data: bytes, content_type: str = "text/csv", cache_control: str | None = None) -> bool: ...
    def list_keys(self, prefix: str) -> list[str]: ...
    def describe(self) -> str: ...


class LocalStorage:
    """Directory-backed object store used for local runs and tests."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        # Lexical check (no filesystem resolution): deterministic under concurrent
        # writers, where resolving half-created directories can differ on Windows.
        parts = key.replace("\\", "/").split("/")
        if not key or key.startswith(("/", "\\")) or ":" in parts[0] or any(p in {"", ".", ".."} for p in parts):
            raise ValueError(f"key escapes storage root: {key!r}")
        return self.root / Path(*parts)

    def get(self, key: str) -> bytes:
        path = self._path(key)
        if not path.is_file():
            raise ObjectNotFound(key)
        return path.read_bytes()

    def sha256_of(self, key: str) -> str | None:
        path = self._path(key)
        return sha256_hex(path.read_bytes()) if path.is_file() else None

    def put(self, key: str, data: bytes, content_type: str = "text/csv", cache_control: str | None = None) -> bool:
        if self.sha256_of(key) == sha256_hex(data):
            return False
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_bytes(data)
        temp.replace(path)  # atomic on the same filesystem
        return True

    def list_keys(self, prefix: str) -> list[str]:
        base = self.root
        return sorted(
            path.relative_to(base).as_posix()
            for path in base.rglob("*")
            if path.is_file() and path.relative_to(base).as_posix().startswith(prefix)
        )

    def describe(self) -> str:
        return f"local:{self.root}"


class S3Storage:
    """S3 backend. Objects are written with their SHA-256 in user metadata."""

    def __init__(self, bucket: str, s3_client):
        self.bucket = bucket
        self.s3 = s3_client

    def get(self, key: str) -> bytes:
        from botocore.exceptions import ClientError

        def _get() -> bytes:
            try:
                return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
            except ClientError as exc:
                if exc.response["Error"]["Code"] in {"NoSuchKey", "404"}:
                    raise ObjectNotFound(key) from exc
                raise

        return with_retry(_get, description=f"s3:GetObject {key}")

    def sha256_of(self, key: str) -> str | None:
        from botocore.exceptions import ClientError

        def _head() -> str | None:
            try:
                response = self.s3.head_object(Bucket=self.bucket, Key=key)
            except ClientError as exc:
                if exc.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                    return None
                raise
            return response.get("Metadata", {}).get(SHA256_METADATA_KEY)

        return with_retry(_head, description=f"s3:HeadObject {key}")

    def put(self, key: str, data: bytes, content_type: str = "text/csv", cache_control: str | None = None) -> bool:
        digest = sha256_hex(data)
        if self.sha256_of(key) == digest:
            return False
        extra = {"CacheControl": cache_control} if cache_control else {}
        with_retry(
            lambda: self.s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                Metadata={SHA256_METADATA_KEY: digest},
                ChecksumAlgorithm="SHA256",  # S3 verifies integrity in transit
                **extra,
            ),
            description=f"s3:PutObject {key}",
        )
        return True

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        paginator = self.s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys.extend(item["Key"] for item in page.get("Contents", []))
        return sorted(keys)

    def describe(self) -> str:
        return f"s3://{self.bucket}"
