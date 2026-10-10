"""boto3 client construction shared by the Lambda and the scripts."""

from __future__ import annotations

from functools import lru_cache

import boto3
from botocore.config import Config

# ETL code paths retry explicitly through etl.retry.with_retry (bounded, logged,
# unit-tested), so by default botocore's own retries are disabled to avoid
# multiplying attempts. Operational scripts call enable_sdk_retries() because
# they make many plain API calls that are not wrapped individually.
_NO_SDK_RETRIES = Config(retries={"total_max_attempts": 1, "mode": "standard"},
                         connect_timeout=5, read_timeout=20)
_SDK_RETRIES = Config(retries={"total_max_attempts": 5, "mode": "standard"},
                      connect_timeout=10, read_timeout=60)
_config = _NO_SDK_RETRIES


def enable_sdk_retries() -> None:
    global _config
    _config = _SDK_RETRIES
    client.cache_clear()


@lru_cache(maxsize=None)
def client(service: str, region: str | None = None):
    return boto3.client(service, region_name=region, config=_config)
