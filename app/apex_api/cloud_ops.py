"""Read-only views of the deployed operations resources (DynamoDB, Lambda, SQS, CloudWatch).

Every call here is a read: Scan/GetItem, GetFunctionConfiguration,
GetFunctionEventInvokeConfig, GetQueueAttributes, DescribeAlarms,
DescribeAlarmHistory, GetMetricStatistics (not GetMetricData, which is outside the
CloudWatch free API allowance). Results are cached briefly to bound request volume.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.apex_api.errors import from_aws, mask
from etl.jobs import is_race_run_key
from etl.status import DynamoStatusStore


class TtlCache:
    def __init__(self) -> None:
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str, ttl_s: float, loader: Callable[[], Any]) -> tuple[Any, float]:
        """Return (value, age_seconds). Loader exceptions propagate (no stale success)."""
        with self._lock:
            hit = self._data.get(key)
            if hit and time.time() - hit[0] < ttl_s:
                return hit[1], time.time() - hit[0]
        value = loader()
        with self._lock:
            self._data[key] = (time.time(), value)
        return value, 0.0

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return value


class CloudOps:
    def __init__(self, clients: Callable[[str], Any], settings, account_id: str):
        self.client = clients
        self.s = settings
        self.account_id = account_id
        self.cache = TtlCache()

    # -- pipeline runs -------------------------------------------------------
    def runs(self) -> tuple[list[dict[str, Any]], float]:
        def load() -> list[dict[str, Any]]:
            try:
                ddb = self.client("dynamodb")
                items = []
                for page in ddb.get_paginator("scan").paginate(TableName=self.s.status_table):
                    items += [DynamoStatusStore._from_attr({"M": item}) for item in page["Items"]
                              # The table also holds season-job items (job#, season#, lock#, quota#).
                              if is_race_run_key(item["dataset_id"]["S"])]
                return sorted(items, key=lambda i: i.get("updated_at") or "", reverse=True)
            except Exception as exc:  # noqa: BLE001
                raise from_aws(exc, "DynamoDB scan") from exc
        return self.cache.get("runs", self.s.status_ttl_s, load)

    # -- operations ------------------------------------------------------------
    def lambda_info(self) -> dict[str, Any]:
        try:
            lam = self.client("lambda")
            fn = lam.get_function_configuration(FunctionName=self.s.etl_function)
            invoke = lam.get_function_event_invoke_config(FunctionName=self.s.etl_function)
        except Exception as exc:  # noqa: BLE001
            raise from_aws(exc, "Lambda describe") from exc
        on_failure = invoke.get("DestinationConfig", {}).get("OnFailure", {}).get("Destination", "")
        # Environment variables are deliberately omitted from the response.
        return {
            "function_name": fn["FunctionName"], "runtime": fn["Runtime"],
            "architecture": (fn.get("Architectures") or ["x86_64"])[0], "memory_mb": fn["MemorySize"],
            "timeout_s": fn["Timeout"], "state": fn.get("State"), "last_update_status": fn.get("LastUpdateStatus"),
            "last_modified": fn["LastModified"], "code_size_bytes": fn["CodeSize"],
            "code_sha256": fn["CodeSha256"][:16], "in_vpc": bool(fn.get("VpcConfig", {}).get("SubnetIds")),
            "subnet_count": len(fn.get("VpcConfig", {}).get("SubnetIds", [])),
            "max_retry_attempts": invoke.get("MaximumRetryAttempts"),
            "max_event_age_s": invoke.get("MaximumEventAgeInSeconds"),
            "on_failure_destination": mask(on_failure.split(":")[-1]) if on_failure else None,
        }

    def lambda_metrics(self, hours: int = 24, function: str | None = None) -> dict[str, Any]:
        function = function or self.s.etl_function
        try:
            cw = self.client("cloudwatch")
            end = datetime.now(timezone.utc)
            start = end - timedelta(hours=hours)
            out: dict[str, Any] = {"window_hours": hours}
            for metric, stat in (("Invocations", "Sum"), ("Errors", "Sum"), ("Throttles", "Sum"),
                                 ("Duration", "Average")):
                points = cw.get_metric_statistics(
                    Namespace="AWS/Lambda", MetricName=metric, StartTime=start, EndTime=end, Period=3600,
                    Statistics=[stat], Dimensions=[{"Name": "FunctionName", "Value": function}],
                )["Datapoints"]
                values = [p[stat] for p in points]
                if stat == "Sum":
                    out[metric.lower()] = int(sum(values))
                else:
                    out["avg_duration_ms"] = round(sum(values) / len(values), 1) if values else None
            return out
        except Exception as exc:  # noqa: BLE001
            raise from_aws(exc, "CloudWatch metrics") from exc

    def dlq(self, queue: str | None = None) -> dict[str, Any]:
        queue = queue or self.s.dlq
        try:
            sqs = self.client("sqs")
            url = sqs.get_queue_url(QueueName=queue)["QueueUrl"]
            attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=[
                "ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible", "MessageRetentionPeriod"])["Attributes"]
        except Exception as exc:  # noqa: BLE001
            raise from_aws(exc, "SQS describe") from exc
        return {"queue_name": queue, "visible": int(attrs["ApproximateNumberOfMessages"]),
                "in_flight": int(attrs["ApproximateNumberOfMessagesNotVisible"]),
                "retention_days": int(attrs["MessageRetentionPeriod"]) // 86400}

    def alarms(self) -> list[dict[str, Any]]:
        try:
            cw = self.client("cloudwatch")
            alarms = cw.describe_alarms(AlarmNamePrefix=self.s.alarm_prefix)["MetricAlarms"]
            result = []
            for alarm in alarms:
                history = cw.describe_alarm_history(AlarmName=alarm["AlarmName"], HistoryItemType="StateUpdate",
                                                    MaxRecords=5)["AlarmHistoryItems"]
                result.append({
                    "name": alarm["AlarmName"], "state": alarm["StateValue"],
                    "description": alarm.get("AlarmDescription"),
                    "metric": f"{alarm.get('Namespace')}/{alarm.get('MetricName')}",
                    "threshold": alarm.get("Threshold"), "comparison": alarm.get("ComparisonOperator"),
                    "state_updated": _iso(alarm.get("StateUpdatedTimestamp")),
                    "actions_enabled": alarm.get("ActionsEnabled"), "action_count": len(alarm.get("AlarmActions", [])),
                    "recent_transitions": [{"at": _iso(h["Timestamp"]), "summary": h["HistorySummary"]} for h in history],
                })
            return result
        except Exception as exc:  # noqa: BLE001
            raise from_aws(exc, "CloudWatch alarms") from exc

    def alert_subscription(self) -> dict[str, Any]:
        """Subscription health only - never the email address."""
        try:
            sns = self.client("sns")
            arn = f"arn:aws:sns:{self.s.region}:{self.account_id}:{self.s.alerts_topic}"
            subs = sns.list_subscriptions_by_topic(TopicArn=arn)["Subscriptions"]
        except Exception as exc:  # noqa: BLE001
            raise from_aws(exc, "SNS describe") from exc
        return {"topic": self.s.alerts_topic, "subscriptions": len(subs),
                "pending_confirmation": sum(1 for s in subs if s["SubscriptionArn"] == "PendingConfirmation")}

    def worker(self) -> dict[str, Any]:
        """The season worker, reported separately from the ETL pipeline it feeds."""
        try:
            fn = self.client("lambda").get_function_configuration(FunctionName=self.s.worker_function)
        except Exception as exc:  # noqa: BLE001
            raise from_aws(exc, "Lambda describe (worker)") from exc
        return {
            "function_name": fn["FunctionName"], "runtime": fn["Runtime"], "memory_mb": fn["MemorySize"],
            "timeout_s": fn["Timeout"], "state": fn.get("State"), "last_modified": fn["LastModified"],
            "code_size_bytes": fn["CodeSize"], "in_vpc": bool(fn.get("VpcConfig", {}).get("SubnetIds")),
            "max_concurrency": getattr(self.s, "worker_concurrency", None),
            "metrics": self.lambda_metrics(function=self.s.worker_function),
            "queue": self.dlq(self.s.job_queue), "dlq": self.dlq(self.s.job_dlq),
        }

    def operations(self) -> tuple[dict[str, Any], float]:
        def load() -> dict[str, Any]:
            parts = {"lambda": self.lambda_info, "metrics": self.lambda_metrics, "dlq": self.dlq,
                     "alarms": self.alarms, "alerts": self.alert_subscription}
            if getattr(self.s, "worker_function", None):
                parts["worker"] = self.worker
            with ThreadPoolExecutor(max_workers=len(parts)) as pool:
                futures = {name: pool.submit(fn) for name, fn in parts.items()}
                return {name: future.result() for name, future in futures.items()}  # first error propagates
        return self.cache.get("ops", self.s.ops_ttl_s, load)
