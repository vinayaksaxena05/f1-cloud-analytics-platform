"""Validate the deployed resources against the documented configuration.

Read-only except for one anonymous HTTPS GET (expected to be denied). Writes
docs/evidence/live-validation.md and appends a summary to the deployment log.

    python scripts/validate_live.py
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

from botocore.exceptions import ClientError

from _cfn import stack_outputs
from _common import ROOT, Names, append_evidence, load_config, setup_logging

from etl.aws import client

OUTPUT = ROOT / "docs" / "evidence" / "live-validation.md"


class Checks:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, str]] = []

    def check(self, area: str, name: str, ok: bool, detail: str) -> None:
        self.rows.append((area, name, "PASS" if ok else "FAIL", detail))

    def info(self, area: str, name: str, detail: str) -> None:
        self.rows.append((area, name, "INFO", detail))

    @property
    def failed(self) -> int:
        return sum(1 for row in self.rows if row[2] == "FAIL")


def validate_s3(names: Names, config: dict, c: Checks, function_arn: str) -> None:
    s3 = client("s3", names.region)
    bucket = names.bucket
    enc = s3.get_bucket_encryption(Bucket=bucket)["ServerSideEncryptionConfiguration"]["Rules"][0]
    algo = enc["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"]
    c.check("S3", "default encryption", algo == "AES256", f"SSE algorithm {algo}")
    pab = s3.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"]
    c.check("S3", "block public access", all(pab.values()), str(pab))
    ownership = s3.get_bucket_ownership_controls(Bucket=bucket)["OwnershipControls"]["Rules"][0]["ObjectOwnership"]
    c.check("S3", "ACLs disabled", ownership == "BucketOwnerEnforced", ownership)
    versioning = s3.get_bucket_versioning(Bucket=bucket).get("Status")
    c.check("S3", "versioning", versioning == "Enabled", str(versioning))
    rules = s3.get_bucket_lifecycle_configuration(Bucket=bucket)["Rules"]
    noncurrent = [r for r in rules if "NoncurrentVersionExpiration" in r]
    days = noncurrent[0]["NoncurrentVersionExpiration"]["NoncurrentDays"] if noncurrent else None
    c.check("S3", "noncurrent version expiry", days == config["limits"]["noncurrent_version_days"], f"{days} days")
    policy = s3.get_bucket_policy(Bucket=bucket)["Policy"]
    c.check("S3", "TLS-only bucket policy", "aws:SecureTransport" in policy and "s3:TlsVersion" in policy,
            "denies non-TLS and TLS < 1.2")
    notification = s3.get_bucket_notification_configuration(Bucket=bucket).get("LambdaFunctionConfigurations", [])
    good = (len(notification) == 1 and notification[0]["LambdaFunctionArn"] == function_arn
            and {r["Name"].lower(): r["Value"] for r in notification[0]["Filter"]["Key"]["FilterRules"]}
            == {"prefix": "raw/", "suffix": "_manifest.json"})
    c.check("S3", "event notification", good, "raw/ + _manifest.json -> ETL Lambda only")
    url = f"https://{bucket}.s3.{names.region}.amazonaws.com/raw/2025/abu_dhabi/_manifest.json"
    try:
        urllib.request.urlopen(url, timeout=10)
        c.check("S3", "anonymous read denied", False, "anonymous GET SUCCEEDED - bucket is public!")
    except urllib.error.HTTPError as exc:
        c.check("S3", "anonymous read denied", exc.code == 403, f"anonymous GET -> HTTP {exc.code}")
    objects = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket)
               for o in page.get("Contents", [])]
    c.info("S3", "current objects", f"{len(objects)} objects, {sum(o['Size'] for o in objects) / 1024:.0f} KiB")


def validate_dynamodb(names: Names, config: dict, c: Checks) -> None:
    ddb = client("dynamodb", names.region)
    table = ddb.describe_table(TableName=names.status_table)["Table"]
    mode = table.get("BillingModeSummary", {}).get("BillingMode", "PROVISIONED")
    tp = table["ProvisionedThroughput"]
    c.check("DynamoDB", "billing mode", mode == "PROVISIONED", mode)
    c.check("DynamoDB", "capacity within free tier",
            tp["ReadCapacityUnits"] <= 25 and tp["WriteCapacityUnits"] <= 25,
            f"{tp['ReadCapacityUnits']} RCU / {tp['WriteCapacityUnits']} WCU (free tier 25/25)")
    sse = table.get("SSEDescription", {}).get("SSEType", "AWS_OWNED_KEY (default)")
    c.check("DynamoDB", "encryption at rest (no KMS fees)", "KMS" not in sse, sse)
    c.check("DynamoDB", "deletion protection", table.get("DeletionProtectionEnabled") is True,
            str(table.get("DeletionProtectionEnabled")))
    pitr = ddb.describe_continuous_backups(TableName=names.status_table)[
        "ContinuousBackupsDescription"]["PointInTimeRecoveryDescription"]["PointInTimeRecoveryStatus"]
    c.check("DynamoDB", "PITR off (billed feature)", pitr == "DISABLED", pitr)
    scaling = client("application-autoscaling", names.region).describe_scalable_targets(
        ServiceNamespace="dynamodb", ResourceIds=[f"table/{names.status_table}"])["ScalableTargets"]
    c.check("DynamoDB", "no auto scaling (would add alarms)", not scaling, f"{len(scaling)} scalable targets")


def validate_lambda(names: Names, config: dict, c: Checks) -> dict:
    lam = client("lambda", names.region)
    fn = lam.get_function_configuration(FunctionName=names.etl_function)
    limits = config["limits"]
    c.check("Lambda", "runtime/arch", fn["Runtime"] == "python3.13" and fn["Architectures"] == ["arm64"],
            f"{fn['Runtime']} {fn['Architectures']}")
    c.check("Lambda", "memory/timeout",
            fn["MemorySize"] == limits["lambda_memory_mb"] and fn["Timeout"] == limits["lambda_timeout_s"],
            f"{fn['MemorySize']} MB / {fn['Timeout']} s")
    c.check("Lambda", "package size", fn["CodeSize"] < 1024 * 1024, f"{fn['CodeSize']} bytes")
    vpc = fn.get("VpcConfig", {})
    subnets = client("ec2", names.region).describe_subnets(SubnetIds=vpc.get("SubnetIds", []))["Subnets"]
    azs = sorted({s["AvailabilityZone"] for s in subnets})
    c.check("Lambda", "private subnets in 2 AZs", len(azs) == 2, ", ".join(azs))
    event_cfg = lam.get_function_event_invoke_config(FunctionName=names.etl_function)
    on_failure = event_cfg.get("DestinationConfig", {}).get("OnFailure", {}).get("Destination", "")
    c.check("Lambda", "async retries + DLQ",
            event_cfg["MaximumRetryAttempts"] == 2 and on_failure.endswith(f":{names.dlq}"),
            f"retries={event_cfg['MaximumRetryAttempts']}, max age {event_cfg['MaximumEventAgeInSeconds']}s, on-failure -> SQS")
    env = fn.get("Environment", {}).get("Variables", {})
    secretish = [k for k in env if any(word in k.upper() for word in ("SECRET", "PASSWORD", "TOKEN", "KEY"))]
    c.check("Lambda", "no secrets in environment", not secretish, f"variables: {sorted(env)}")
    tags = lam.list_tags(Resource=fn["FunctionArn"])["Tags"]
    c.check("Tagging", "project tags on Lambda", tags.get("Project") == names.tags["Project"],
            f"Project={tags.get('Project')}, CostCenter={tags.get('CostCenter')}")
    log_group = fn.get("LoggingConfig", {}).get("LogGroup")
    groups = client("logs", names.region).describe_log_groups(logGroupNamePrefix=log_group)["logGroups"]
    retention = groups[0].get("retentionInDays") if groups else None
    c.check("Logs", "retention", retention == limits["log_retention_days"], f"{log_group}: {retention} days")
    return fn


def validate_iam(names: Names, role_arn: str, dlq_arn: str, c: Checks) -> None:
    iam = client("iam", names.region)
    bucket_arn = f"arn:aws:s3:::{names.bucket}"
    table_arn = f"arn:aws:dynamodb:{names.region}:{names.account_id}:table/{names.status_table}"
    cases = [
        ("s3:GetObject", f"{bucket_arn}/raw/2025/x/laps.csv", True),
        ("s3:PutObject", f"{bucket_arn}/raw/2025/x/laps.csv", False),
        ("s3:PutObject", f"{bucket_arn}/curated/2025/x/data.csv", True),
        ("s3:DeleteObject", f"{bucket_arn}/curated/2025/x/data.csv", False),
        ("s3:GetObject", "arn:aws:s3:::some-other-bucket/x", False),
        ("s3:PutBucketPolicy", bucket_arn, False),
        ("dynamodb:UpdateItem", table_arn, True),
        ("dynamodb:Scan", table_arn, False),
        ("dynamodb:DeleteTable", table_arn, False),
        ("sqs:SendMessage", dlq_arn, True),
        ("iam:CreateUser", "*", False),
    ]
    for action, resource, expected in cases:
        result = iam.simulate_principal_policy(PolicySourceArn=role_arn, ActionNames=[action],
                                               ResourceArns=[resource])["EvaluationResults"][0]
        allowed = result["EvalDecision"] == "allowed"
        short = resource.replace(names.account_id, "<acct>").replace(names.bucket, "<bucket>")
        c.check("IAM", f"{action} on {short}", allowed == expected,
                f"expected {'allow' if expected else 'deny'}, got {result['EvalDecision']}")


def validate_network(names: Names, c: Checks, vpc_id: str) -> None:
    ec2 = client("ec2", names.region)
    igws = ec2.describe_internet_gateways(Filters=[{"Name": "attachment.vpc-id", "Values": [vpc_id]}])["InternetGateways"]
    c.check("Network", "no internet gateway", not igws, f"{len(igws)} attached")
    nats = ec2.describe_nat_gateways(Filters=[{"Name": "vpc-id", "Values": [vpc_id]},
                                              {"Name": "state", "Values": ["pending", "available"]}])["NatGateways"]
    c.check("Network", "no NAT gateway", not nats, f"{len(nats)} found")
    endpoints = ec2.describe_vpc_endpoints(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])["VpcEndpoints"]
    types = sorted(f"{e['ServiceName'].split('.')[-1]}:{e['VpcEndpointType']}" for e in endpoints)
    c.check("Network", "gateway endpoints only", all(e["VpcEndpointType"] == "Gateway" for e in endpoints)
            and len(endpoints) == 2, ", ".join(types))
    routes = [r for rt in ec2.describe_route_tables(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])["RouteTables"]
              for r in rt["Routes"]]
    default_routes = [r for r in routes if r.get("DestinationCidrBlock") == "0.0.0.0/0"]
    c.check("Network", "no default route to internet", not default_routes, f"{len(routes)} routes, none 0.0.0.0/0")
    addresses = ec2.describe_addresses()["Addresses"]
    c.check("Network", "no Elastic IPs (public IPv4 is billed)", not addresses, f"{len(addresses)} in region")


def validate_monitoring(names: Names, c: Checks, topic_arn: str) -> None:
    cw = client("cloudwatch", names.region)
    alarms = [a for page in cw.get_paginator("describe_alarms").paginate() for a in page["MetricAlarms"]]
    ours = [a for a in alarms if a["AlarmName"].startswith("f1cap")]
    c.check("Monitoring", "alarms wired to SNS", len(ours) == 3 and all(topic_arn in a["AlarmActions"] for a in ours),
            "; ".join(f"{a['AlarmName']}={a['StateValue']}" for a in ours))
    c.check("Monitoring", "alarm count within free tier", len(alarms) <= 10, f"{len(alarms)} alarms in region")
    for alarm in ours:
        history = cw.describe_alarm_history(AlarmName=alarm["AlarmName"], HistoryItemType="StateUpdate",
                                            MaxRecords=10)["AlarmHistoryItems"]
        to_alarm = [h for h in history if "to ALARM" in h["HistorySummary"]]
        if to_alarm:
            c.info("Monitoring", f"{alarm['AlarmName']} history",
                   f"entered ALARM at {to_alarm[0]['Timestamp'].astimezone(timezone.utc):%Y-%m-%d %H:%M UTC}")
    metrics = cw.list_metrics(Namespace="F1CloudAnalytics")["Metrics"]
    c.check("Monitoring", "custom metrics within free tier", len(metrics) <= 10,
            f"{len(metrics)} custom metrics: {sorted({m['MetricName'] for m in metrics})}")
    subs = client("sns", names.region).list_subscriptions_by_topic(TopicArn=topic_arn)["Subscriptions"]
    pending = [s for s in subs if s["SubscriptionArn"] == "PendingConfirmation"]
    if subs:
        c.check("Monitoring", "email subscription confirmed", not pending,
                "confirmed" if not pending else "PendingConfirmation - click the link in the AWS email")
    budgets = client("budgets", "us-east-1").describe_budgets(AccountId=names.account_id)["Budgets"]
    credit = [b for b in budgets if b["BudgetName"] == names.credit_budget]
    c.check("Cost", "credit-usage budget", bool(credit) and credit[0]["CostTypes"]["IncludeCredit"] is False,
            "exists, excludes credits so credit-funded usage is visible" if credit else "missing")
    for budget in budgets:
        spend = budget.get("CalculatedSpend", {}).get("ActualSpend", {})
        c.info("Cost", f"budget '{budget['BudgetName']}'",
               f"actual {spend.get('Amount')} {spend.get('Unit')} this month "
               f"(IncludeCredit={budget['CostTypes'].get('IncludeCredit')})")


def main() -> int:
    setup_logging()
    config = load_config()
    names = Names(config)
    cfn = client("cloudformation", names.region)
    app = stack_outputs(cfn, names.stacks["app"])
    network = stack_outputs(cfn, names.stacks["network"])
    c = Checks()

    validate_s3(names, config, c, app["FunctionArn"])
    validate_dynamodb(names, config, c)
    validate_lambda(names, config, c)
    validate_iam(names, app["RoleArn"], app["DeadLetterQueueArn"], c)
    validate_network(names, c, network["VpcId"])
    validate_monitoring(names, c, app["AlertsTopicArn"])

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Live Validation Report", "",
        f"_Generated {stamp} by `scripts/validate_live.py` against region `{names.region}`. "
        "Account ID masked. Re-run the script to refresh._", "",
        f"**Result: {len(c.rows) - c.failed - sum(1 for r in c.rows if r[2] == 'INFO')} passed, "
        f"{c.failed} failed.**", "",
        "| Area | Check | Result | Detail |", "|---|---|---|---|",
    ]
    for area, name, result, detail in c.rows:
        lines.append(f"| {area} | {name} | {result} | {names.masked(detail).replace('|', '/')} |")
    OUTPUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for area, name, result, detail in c.rows:
        print(f"[{result}] {area} / {name}: {names.masked(detail)}")
    append_evidence(f"live validation ({c.failed} failed)", [
        f"{result} {area}/{name}" for area, name, result, _ in c.rows if result != "INFO"
    ] + [f"full report: docs/evidence/live-validation.md"])
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())
