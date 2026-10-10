"""Run-status store: idempotency guard and operational record for each dataset.

One item per dataset (``2025/abu_dhabi``) holds the latest run. A run must
*claim* the dataset before doing work. The claim succeeds only when:

* the dataset has never been processed, or
* the input fingerprint changed (new or corrected data), or
* the previous run FAILED (retryable), or
* the previous run is IN_PROGRESS but its lease expired (crashed / timed out).

Duplicate S3 events, Lambda async retries after success, and manual re-invocations
therefore become cheap no-ops. Completion updates are conditional on the run id,
so a superseded run cannot overwrite a newer run's status.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from etl.retry import with_retry

IN_PROGRESS = "IN_PROGRESS"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"        # unexpected / transient error; a retry may succeed
REJECTED = "REJECTED"    # input violated its contract; retrying the same input is pointless

MAX_STORED_ERRORS = 5


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class ClaimResult:
    claimed: bool
    # claimed: new | input_changed | retry_after_failure | lease_expired | resumed_after_crash
    # skipped: duplicate | in_progress | already_rejected
    reason: str
    previous_status: str | None = None


class RunOwnershipLost(Exception):
    """Another run claimed the dataset after this run started."""


class StatusStore(Protocol):
    def claim(self, dataset_id: str, fingerprint: str, run_id: str, lease_s: int) -> ClaimResult: ...
    def assert_owner(self, dataset_id: str, run_id: str) -> None: ...
    def complete(self, dataset_id: str, run_id: str, status: str, details: dict[str, Any]) -> None: ...
    def get(self, dataset_id: str) -> dict[str, Any] | None: ...


def _decide(item: dict[str, Any] | None, fingerprint: str, now: float, run_id: str = "") -> ClaimResult:
    """Pure claim decision shared by both backends (and unit-tested directly)."""
    if item is None:
        return ClaimResult(True, "new")
    status = item.get("status")
    if item.get("input_fingerprint") != fingerprint:
        # New or corrected input always wins, even over a live run: the older run
        # loses ownership and is stopped by assert_owner() before it publishes.
        return ClaimResult(True, "input_changed", status)
    if status == FAILED:
        return ClaimResult(True, "retry_after_failure", status)
    if status == IN_PROGRESS:
        # Lambda async retries reuse the request id, and only start after the
        # previous attempt ended, so our own IN_PROGRESS item means it crashed.
        if run_id and item.get("run_id") == run_id:
            return ClaimResult(True, "resumed_after_crash", status)
        if float(item.get("lease_expires_at", 0)) <= now:
            return ClaimResult(True, "lease_expired", status)
        return ClaimResult(False, "in_progress", status)
    if status == REJECTED:
        return ClaimResult(False, "already_rejected", status)
    return ClaimResult(False, "duplicate", status)


def _completion_fields(status: str, details: dict[str, Any]) -> dict[str, Any]:
    fields = {"status": status, "finished_at": utc_now_iso(), "updated_at": utc_now_iso()}
    for key, value in details.items():
        if key == "errors":
            value = [str(error)[:500] for error in value][:MAX_STORED_ERRORS]
        fields[key] = value
    return fields


class LocalStatusStore:
    """JSON-file status store for local runs and tests (single process)."""

    def __init__(self, path: Path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.Lock()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, items: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(items, indent=2, sort_keys=True, default=str), encoding="utf-8")
        temp.replace(self.path)

    def claim(self, dataset_id: str, fingerprint: str, run_id: str, lease_s: int) -> ClaimResult:
        with self._lock:
            items = self._load()
            item = items.get(dataset_id)
            now = self.clock()
            decision = _decide(item, fingerprint, now, run_id)
            if decision.claimed:
                attempts = (item or {}).get("attempts", 0) + 1
                items[dataset_id] = {
                    "dataset_id": dataset_id,
                    "status": IN_PROGRESS,
                    "input_fingerprint": fingerprint,
                    "run_id": run_id,
                    "lease_expires_at": now + lease_s,
                    "attempts": attempts,
                    "started_at": utc_now_iso(),
                    "updated_at": utc_now_iso(),
                }
                self._save(items)
            return decision

    def assert_owner(self, dataset_id: str, run_id: str) -> None:
        item = self._load().get(dataset_id)
        if not item or item.get("run_id") != run_id:
            raise RunOwnershipLost(dataset_id)

    def complete(self, dataset_id: str, run_id: str, status: str, details: dict[str, Any]) -> None:
        with self._lock:
            items = self._load()
            item = items.get(dataset_id)
            if not item or item.get("run_id") != run_id:
                raise RunOwnershipLost(dataset_id)
            item.update(_completion_fields(status, details))
            item.pop("lease_expires_at", None)
            self._save(items)

    def get(self, dataset_id: str) -> dict[str, Any] | None:
        return self._load().get(dataset_id)


class DynamoStatusStore:
    """DynamoDB-backed status store using conditional writes."""

    def __init__(self, table_name: str, dynamodb_client, clock=time.time):
        self.table = table_name
        self.ddb = dynamodb_client
        self.clock = clock

    @staticmethod
    def _to_attr(value: Any) -> dict[str, Any]:
        if value is None:
            return {"NULL": True}
        if isinstance(value, bool):
            return {"BOOL": value}
        if isinstance(value, (int, float)):
            return {"N": repr(value) if isinstance(value, float) else str(value)}
        if isinstance(value, (list, tuple)):
            return {"L": [DynamoStatusStore._to_attr(item) for item in value]}
        if isinstance(value, dict):
            return {"M": {key: DynamoStatusStore._to_attr(item) for key, item in value.items()}}
        return {"S": str(value)}

    @staticmethod
    def _from_attr(attr: dict[str, Any]) -> Any:
        (kind, value), = attr.items()
        if kind == "NULL":
            return None
        if kind == "N":
            number = float(value)
            return int(number) if number.is_integer() and "." not in value else number
        if kind == "L":
            return [DynamoStatusStore._from_attr(item) for item in value]
        if kind == "M":
            return {key: DynamoStatusStore._from_attr(item) for key, item in value.items()}
        return value

    def get(self, dataset_id: str) -> dict[str, Any] | None:
        response = with_retry(
            lambda: self.ddb.get_item(
                TableName=self.table, Key={"dataset_id": {"S": dataset_id}}, ConsistentRead=True
            ),
            description="dynamodb:GetItem",
        )
        item = response.get("Item")
        return {key: self._from_attr(value) for key, value in item.items()} if item else None

    def claim(self, dataset_id: str, fingerprint: str, run_id: str, lease_s: int) -> ClaimResult:
        from botocore.exceptions import ClientError

        now = self.clock()
        current = self.get(dataset_id)
        decision = _decide(current, fingerprint, now, run_id)
        if not decision.claimed:
            return decision
        # Optimistic concurrency: the write only succeeds if the item is still in
        # the state we based our decision on (same run_id, or still absent).
        if current is None:
            condition = "attribute_not_exists(dataset_id)"
            values: dict[str, Any] = {}
        else:
            condition = "run_id = :expected_run"
            values = {":expected_run": {"S": str(current.get("run_id"))}}
        try:
            with_retry(
                lambda: self.ddb.update_item(
                    TableName=self.table,
                    Key={"dataset_id": {"S": dataset_id}},
                    UpdateExpression=(
                        "SET #s = :in_progress, input_fingerprint = :fp, run_id = :run, "
                        "lease_expires_at = :lease, started_at = :now_iso, updated_at = :now_iso "
                        "REMOVE errors, finished_at, outputs ADD attempts :one"
                    ),
                    ConditionExpression=condition,
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={
                        ":in_progress": {"S": IN_PROGRESS},
                        ":fp": {"S": fingerprint},
                        ":run": {"S": run_id},
                        ":lease": {"N": str(int(now + lease_s))},
                        ":now_iso": {"S": utc_now_iso()},
                        ":one": {"N": "1"},
                        **values,
                    },
                ),
                description="dynamodb:UpdateItem claim",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # Someone else claimed between our read and write.
                return ClaimResult(False, "in_progress", IN_PROGRESS)
            raise
        return decision

    def assert_owner(self, dataset_id: str, run_id: str) -> None:
        item = self.get(dataset_id)
        if not item or item.get("run_id") != run_id:
            raise RunOwnershipLost(dataset_id)

    def complete(self, dataset_id: str, run_id: str, status: str, details: dict[str, Any]) -> None:
        from botocore.exceptions import ClientError

        fields = _completion_fields(status, details)
        names = {f"#f{index}": key for index, key in enumerate(fields)}
        values = {f":v{index}": self._to_attr(value) for index, value in enumerate(fields.values())}
        assignments = ", ".join(f"#f{index} = :v{index}" for index in range(len(fields)))
        try:
            with_retry(
                lambda: self.ddb.update_item(
                    TableName=self.table,
                    Key={"dataset_id": {"S": dataset_id}},
                    UpdateExpression=f"SET {assignments} REMOVE lease_expires_at",
                    ConditionExpression="run_id = :run",
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues={**values, ":run": {"S": run_id}},
                ),
                description="dynamodb:UpdateItem complete",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise RunOwnershipLost(dataset_id) from exc
            raise
