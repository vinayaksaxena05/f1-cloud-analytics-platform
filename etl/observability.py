"""Structured JSON logging and CloudWatch Embedded Metric Format (EMF) metrics.

In Lambda, a JSON object printed to stdout in EMF shape is turned into
CloudWatch metrics by the Logs service, with no PutMetricData calls and no extra
IAM permissions. Locally the same line is just a log record.

Custom metric budget: CloudWatch includes 10 custom metrics per month at no
charge. This module publishes exactly the metrics in ``METRIC_NAMES`` with one
dimension set, i.e. 6 custom metrics.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

NAMESPACE = "F1CloudAnalytics"
DIMENSION_NAME = "Pipeline"
DIMENSION_VALUE = "race-etl"
METRIC_NAMES = (
    "DatasetsSucceeded", "DatasetsRejected", "DatasetsSkipped",
    "RowsIn", "RowsRejected", "DurationMs",
)
_UNITS = {"DurationMs": "Milliseconds"}

_STANDARD_ATTRS = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Replace any existing root handlers (incl. Lambda's) with a JSON handler."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("botocore", "boto3", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def emit_metrics(values: dict[str, float], properties: dict[str, Any] | None = None) -> dict[str, Any]:
    """Print one EMF record. Unknown metric names are rejected to protect the free-tier budget."""
    unknown = set(values) - set(METRIC_NAMES)
    if unknown:
        raise ValueError(f"unregistered metrics {sorted(unknown)}; add to METRIC_NAMES deliberately")
    record: dict[str, Any] = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [{
                "Namespace": NAMESPACE,
                "Dimensions": [[DIMENSION_NAME]],
                "Metrics": [{"Name": name, "Unit": _UNITS.get(name, "Count")} for name in values],
            }],
        },
        DIMENSION_NAME: DIMENSION_VALUE,
        **values,
        **(properties or {}),
    }
    print(json.dumps(record, default=str), flush=True)
    return record
