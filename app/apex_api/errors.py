"""Typed API errors and translation of AWS SDK failures into honest HTTP responses.

A failed AWS call is never turned into a successful-looking response: it becomes
an error with a stable machine-readable code the frontend can explain.
"""

from __future__ import annotations

import re

ACCOUNT_ID = re.compile(r"\b\d{12}\b")


def mask(text: str) -> str:
    """Mask 12-digit AWS account IDs in anything that may reach the browser."""
    return ACCOUNT_ID.sub(lambda m: f"{m.group()[:4]}****{m.group()[-4:]}", text)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = mask(message)


def from_aws(exc: Exception, action: str) -> ApiError:
    """Map a botocore/boto3 exception to an ApiError without leaking request details."""
    from botocore.exceptions import (
        ClientError, EndpointConnectionError, NoCredentialsError, NoRegionError,
        PartialCredentialsError, ConnectTimeoutError, ReadTimeoutError, TokenRetrievalError,
    )
    if isinstance(exc, (NoCredentialsError, PartialCredentialsError, TokenRetrievalError)):
        return ApiError(503, "aws_credentials_unavailable",
                        f"{action}: AWS credentials are not available. Run 'aws configure' or 'aws sso login'.")
    if isinstance(exc, NoRegionError):
        return ApiError(503, "aws_region_missing", f"{action}: no AWS region configured.")
    if isinstance(exc, (EndpointConnectionError, ConnectTimeoutError, ReadTimeoutError)):
        return ApiError(503, "aws_unreachable", f"{action}: AWS endpoint unreachable (network?).")
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "Unknown")
        if code in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "AuthorizationError"}:
            return ApiError(403, "aws_access_denied", f"{action}: access denied for the configured AWS identity.")
        if code in {"ExpiredToken", "ExpiredTokenException", "InvalidClientTokenId", "UnrecognizedClientException",
                    "SignatureDoesNotMatch"}:
            return ApiError(401, "aws_credentials_invalid", f"{action}: AWS credentials are invalid or expired.")
        if code in {"NoSuchKey", "NoSuchBucket", "ResourceNotFoundException", "ResourceNotFound",
                    "AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist", "404"}:
            return ApiError(404, "aws_resource_missing", f"{action}: resource not found ({code}).")
        if code in {"Throttling", "ThrottlingException", "TooManyRequestsException", "SlowDown",
                    "ProvisionedThroughputExceededException", "RequestLimitExceeded"}:
            return ApiError(503, "aws_throttled", f"{action}: AWS throttled the request after retries.")
        return ApiError(502, "aws_error", f"{action}: AWS returned {code}.")
    return ApiError(500, "internal_error", f"{action}: {type(exc).__name__}")
