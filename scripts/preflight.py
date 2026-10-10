"""Pre-deployment checks. Read-only: creates, modifies and deletes nothing.

Checks identity, region, account plan/credits, Lambda limits, the cost guard on
every template, CloudFormation template validity, CloudWatch alarm budget, and
resource-name collisions with anything not owned by this project's stacks.

    python scripts/preflight.py
Exit code 0 = safe to deploy, 1 = at least one FAIL.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone

from botocore.exceptions import ClientError

from _cfn import MAX_ALARMS_TOTAL, TEMPLATES, cost_guard_violations, count_alarms, load_template, stack_resources, stack_status
from _common import Names, append_evidence, load_config, mask_account, setup_logging

from etl.aws import client


class Report:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failed = False

    def add(self, level: str, check: str, detail: str) -> None:
        self.failed |= level == "FAIL"
        line = f"[{level}] {check}: {detail}"
        self.lines.append(line)
        print(line)


def our_physical_ids(names: Names) -> set[str]:
    cfn = client("cloudformation", names.region)
    ids: set[str] = set()
    for stack in names.stacks.values():
        if stack_status(cfn, stack):
            ids |= {r.get("PhysicalResourceId", "") for r in stack_resources(cfn, stack)}
    return ids


def check_collisions(names: Names, report: Report) -> None:
    owned = our_physical_ids(names)
    region = names.region

    s3 = client("s3", region)
    try:
        s3.head_bucket(Bucket=names.bucket, ExpectedBucketOwner=names.account_id)
        detail = "exists, owned by this account" + (" and managed by our stack" if names.bucket in owned else "")
        report.add("PASS" if names.bucket in owned else "FAIL", "bucket name", detail
                   if names.bucket in owned else f"{detail} but NOT managed by our stack - refusing to adopt")
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in {"404", "NoSuchBucket"}:
            report.add("PASS", "bucket name", "available")
        else:
            report.add("FAIL", "bucket name", f"taken or inaccessible ({code}) - choose another name")

    checks = [
        ("dynamodb table", lambda: client("dynamodb", region).describe_table(TableName=names.status_table),
         names.status_table, "ResourceNotFoundException"),
        ("lambda function", lambda: client("lambda", region).get_function(FunctionName=names.etl_function),
         names.etl_function, "ResourceNotFoundException"),
        ("sqs queue", lambda: client("sqs", region).get_queue_url(QueueName=names.dlq),
         None, "AWS.SimpleQueueService.NonExistentQueue"),
    ]
    for label, call, physical_id, not_found_code in checks:
        try:
            response = call()
            pid = physical_id or response.get("QueueUrl")
            managed = pid in owned
            report.add("PASS" if managed else "FAIL", label,
                       "exists and managed by our stack" if managed else "exists outside our stacks - refusing to overwrite")
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code in {not_found_code, "QueueDoesNotExist"}:
                report.add("PASS", label, "available")
            else:
                report.add("FAIL", label, f"unexpected error {code}")

    log_group = f"/aws/lambda/{names.etl_function}"
    groups = client("logs", region).describe_log_groups(logGroupNamePrefix=log_group)["logGroups"]
    exists = any(g["logGroupName"] == log_group for g in groups)
    if not exists:
        report.add("PASS", "log group", "available")
    else:
        managed = log_group in owned
        report.add("PASS" if managed else "FAIL", "log group",
                   "managed by our stack" if managed else "exists outside our stacks (CloudFormation would fail)")

    topics = client("sns", region).list_topics()["Topics"]
    clash = [t["TopicArn"] for t in topics if t["TopicArn"].endswith(f":{names.alerts_topic}")]
    if clash and clash[0] not in owned:
        report.add("FAIL", "sns topic", "exists outside our stacks")
    else:
        report.add("PASS", "sns topic", "managed by our stack" if clash else "available")


def main() -> int:
    setup_logging()
    config = load_config()
    names = Names(config)
    report = Report()

    identity = client("sts", names.region).get_caller_identity()
    user = identity["Arn"].split(":")[-1]
    report.add("PASS", "identity", f"account {mask_account(identity['Account'])}, principal {user}")
    report.add("PASS", "region", names.region)

    try:
        plan = client("freetier", "us-east-1").get_account_plan_state()
        credits = plan.get("accountPlanRemainingCredits", {})
        expiry = plan.get("accountPlanExpirationDate")
        days_left = (expiry - datetime.now(timezone.utc)).days if expiry else None
        level = "WARN" if days_left is not None and days_left < 30 else "PASS"
        report.add(level, "account plan",
                   f"{plan.get('accountPlanType')} / {plan.get('accountPlanStatus')}, credits "
                   f"{credits.get('amount')} {credits.get('unit')}, plan ends in {days_left} days "
                   "(Free plan accounts close at expiry unless upgraded)")
    except ClientError as exc:
        report.add("WARN", "account plan", f"could not read ({exc.response['Error']['Code']})")

    limits = client("lambda", names.region).get_account_settings()["AccountLimit"]
    report.add("PASS", "lambda limits",
               f"concurrency {limits['ConcurrentExecutions']} (reserved concurrency not possible below 100; "
               f"bounded by account limit), max zipped code {limits['CodeSizeZipped'] // 1024 // 1024} MB")

    cfn = client("cloudformation", names.region)
    template_alarms = 0
    for layer, path in TEMPLATES.items():
        template = load_template(path)
        violations = cost_guard_violations(template)
        if violations:
            for violation in violations:
                report.add("FAIL", f"cost guard {layer}", violation)
        else:
            report.add("PASS", f"cost guard {layer}",
                       f"{len(template['Resources'])} resources, all on the zero-cost allowlist")
        try:
            cfn.validate_template(TemplateBody=path.read_text(encoding="utf-8"))
            report.add("PASS", f"template {layer}", "valid")
        except ClientError as exc:
            report.add("FAIL", f"template {layer}", exc.response["Error"]["Message"])
        template_alarms += count_alarms(template)

    cloudwatch = client("cloudwatch", names.region)
    existing = [a["AlarmName"] for page in cloudwatch.get_paginator("describe_alarms").paginate()
                for a in page["MetricAlarms"]]
    ours = [name for name in existing if name.startswith(config["project"]["name"])]
    projected = len(existing) - len(ours) + template_alarms
    report.add("PASS" if projected <= MAX_ALARMS_TOTAL else "FAIL", "alarm budget",
               f"{projected} alarms after deploy in {names.region} (free tier {MAX_ALARMS_TOTAL})")

    for layer, stack in names.stacks.items():
        status = stack_status(cfn, stack)
        level = "FAIL" if status and ("ROLLBACK_COMPLETE" == status or status.endswith("_FAILED")) else "PASS"
        report.add(level, f"stack {stack}", status or "not deployed")

    check_collisions(names, report)

    verdict = "FAIL" if report.failed else "PASS"
    print(f"\nPREFLIGHT {verdict}")
    append_evidence(f"preflight ({verdict})", [names.masked(line) for line in report.lines])
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
