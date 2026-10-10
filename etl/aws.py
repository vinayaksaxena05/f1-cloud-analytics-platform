"""boto3 client construction shared by the Lambda and the scripts."""

from __future__ import annotations

from functools import lru_cache

import boto3
from botocore.config import Config

# Retries are handled explicitly by etl.retry.with_retry so behaviour is
# bounded, logged and unit-tested. total_max_attempts=1 disables botocore's own.
_NO_SDK_RETRIES = Config(
    retries={"total_max_attempts": 1, "mode": "standard"},
    connect_timeout=5,
    read_timeout=20,
)


@lru_cache(maxsize=None)
def client(service: str, region: str | None = None):
    return boto3.client(service, region_name=region, config=_NO_SDK_RETRIES)
