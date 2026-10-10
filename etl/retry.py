"""Bounded retry with exponential backoff and full jitter for transient failures.

Only errors classified as transient are retried; data/contract errors fail fast.
boto3 clients created by this project disable their own retries (see
``etl.aws.client``) so attempts are not multiplied.
"""

from __future__ import annotations

import logging
import random
import time
from typing import Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

TRANSIENT_AWS_CODES = frozenset({
    "Throttling", "ThrottlingException", "ThrottledException", "TooManyRequestsException",
    "ProvisionedThroughputExceededException", "RequestLimitExceeded", "SlowDown",
    "InternalError", "InternalServerError", "ServiceUnavailable", "RequestTimeout",
    "RequestTimeoutException", "TransactionInProgressException",
})


class TransientError(Exception):
    """Raised by project code for failures that are safe to retry."""


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, (TransientError, ConnectionError, TimeoutError)):
        return True
    try:  # botocore is optional for pure-local use
        from botocore.exceptions import ClientError, ConnectionError as BotoConnectionError
        from botocore.exceptions import ReadTimeoutError
    except ImportError:  # pragma: no cover
        return False
    if isinstance(exc, (BotoConnectionError, ReadTimeoutError)):
        return True
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return code in TRANSIENT_AWS_CODES or status >= 500
    return False


def with_retry(
    operation: Callable[[], T],
    *,
    description: str,
    attempts: int = 4,
    base_delay_s: float = 0.2,
    max_delay_s: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run ``operation`` up to ``attempts`` times, retrying only transient errors."""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as exc:
            if not is_transient(exc) or attempt == attempts:
                raise
            delay = random.uniform(0, min(max_delay_s, base_delay_s * 2 ** (attempt - 1)))
            logger.warning(
                "transient failure, retrying",
                extra={"operation": description, "attempt": attempt, "max_attempts": attempts,
                       "delay_s": round(delay, 3), "error": repr(exc)},
            )
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover
