"""Idempotent deployment of the whole platform. Safe to re-run.

Order:
  1. preflight (read-only; aborts on any FAIL)
  2. storage stack  (S3 data lake, DynamoDB status table)
  3. network stack  (private VPC, 2 AZs, gateway endpoints)
  4. Lambda package -> s3://<bucket>/artifacts/lambda/<name>-<sha>.zip
  5. app stack      (role, Lambda, DLQ, alarms, SNS)
  6. S3 -> Lambda notification for raw/**/_manifest.json
  7. credit-usage budget (free) so credit-funded spend is visible

    python scripts/deploy.py [--alert-email-from-budget "No-spend Budget"] [--skip-preflight]

The alert email is copied from an existing AWS Budgets subscriber so it never
appears in source control or logs.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from botocore.exceptions import ClientError

from _cfn import TEMPLATES, deploy_stack, stack_outputs
from _common import ROOT, Names, append_evidence, load_config, setup_logging
from package_lambda import build_zip, upload

from etl.aws import client


def budget_email(names: Names, budget_name: str) -> str:
    budgets = client("budgets", "us-east-1")
    notifications = budgets.describe_notifications_for_budget(
        AccountId=names.account_id, BudgetName=budget_name)["Notifications"]
    for notification in notifications:
        subscribers = budgets.describe_subscribers_for_notification(
            AccountId=names.account_id, BudgetName=budget_name, Notification=notification)["Subscribers"]
        for subscriber in subscribers:
            if subscriber["SubscriptionType"] == "EMAIL":
                return subscriber["Address"]
    return ""


def configure_bucket_notification(names: Names, function_arn: str, config: dict) -> str:
    s3 = client("s3", names.region)
    desired = {
        "LambdaFunctionConfigurations": [{
            "Id": "f1cap-raw-manifest-to-etl",
            "LambdaFunctionArn": function_arn,
            "Events": ["s3:ObjectCreated:*"],
            "Filter": {"Key": {"FilterRules": [
                {"Name": "prefix", "Value": f"{config['lake']['raw_prefix']}/"},
                {"Name": "suffix", "Value": config["lake"]["manifest_name"]},
            ]}},
        }],
    }
    current = s3.get_bucket_notification_configuration(Bucket=names.bucket)
    current.pop("ResponseMetadata", None)
    foreign = {k: v for k, v in current.items() if k != "LambdaFunctionConfigurations" and v}
    foreign_lambdas = [c for c in current.get("LambdaFunctionConfigurations", [])
                       if c.get("Id") != "f1cap-raw-manifest-to-etl"]
    if foreign or foreign_lambdas:
        raise RuntimeError("bucket has notification config not created by this project; refusing to overwrite")
    existing = current.get("LambdaFunctionConfigurations", [])
    if existing and existing[0]["LambdaFunctionArn"] == function_arn and \
            existing[0]["Filter"] == desired["LambdaFunctionConfigurations"][0]["Filter"]:
        return "bucket notification: unchanged"
    s3.put_bucket_notification_configuration(Bucket=names.bucket, NotificationConfiguration=desired)
    return "bucket notification: configured (raw/ + _manifest.json -> ETL Lambda)"


def ensure_credit_budget(names: Names, email: str) -> str:
    """A COST budget that EXCLUDES credits, so credit-funded usage triggers alerts.

    The account's existing no-spend budget includes credits and would stay at 0.
    Budgets with notifications are free (AWS Budgets pricing).
    """
    budgets = client("budgets", "us-east-1")
    name = names.credit_budget
    budget = {
        "BudgetName": name,
        "BudgetLimit": {"Amount": "1.0", "Unit": "USD"},
        "TimeUnit": "MONTHLY",
        "BudgetType": "COST",
        "CostTypes": {
            "IncludeCredit": False, "IncludeRefund": False, "IncludeTax": True,
            "IncludeSubscription": True, "IncludeRecurring": True, "IncludeOtherSubscription": True,
            "IncludeSupport": True, "IncludeDiscount": True, "IncludeUpfront": True,
            "UseBlended": False, "UseAmortized": False,
        },
    }
    notification = {"NotificationType": "ACTUAL", "ComparisonOperator": "GREATER_THAN",
                    "Threshold": 10.0, "ThresholdType": "PERCENTAGE"}  # > USD 0.10 gross
    try:
        budgets.describe_budget(AccountId=names.account_id, BudgetName=name)
        budgets.update_budget(AccountId=names.account_id, NewBudget=budget)
        return f"budget {name}: updated (gross spend incl. credit-covered, alert > USD 0.10)"
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NotFoundException":
            raise
    subscribers = [{"SubscriptionType": "EMAIL", "Address": email}] if email else []
    budgets.create_budget(
        AccountId=names.account_id, Budget=budget,
        NotificationsWithSubscribers=[{"Notification": notification, "Subscribers": subscribers}] if subscribers else [],
    )
    return f"budget {name}: created (gross spend incl. credit-covered, alert > USD 0.10)"


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy the F1 Cloud Analytics Platform.")
    parser.add_argument("--alert-email-from-budget", default="No-spend Budget",
                        help="Existing budget whose email subscriber receives alerts ('' to disable)")
    parser.add_argument("--skip-preflight", action="store_true")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    limits = config["limits"]
    log: list[str] = ["command: python scripts/deploy.py " + " ".join(sys.argv[1:])]

    if not args.skip_preflight:
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "preflight.py")])
        if result.returncode != 0:
            print("Preflight failed; nothing deployed.")
            return 1

    cfn = client("cloudformation", names.region)
    tags = names.tags

    log += deploy_stack(cfn, names.stacks["storage"], TEMPLATES["storage"], {
        "BucketName": names.bucket,
        "StatusTableName": names.status_table,
        "NoncurrentVersionDays": limits["noncurrent_version_days"],
        "StatusTableRcu": limits["status_table_rcu"],
        "StatusTableWcu": limits["status_table_wcu"],
    }, tags)

    log += deploy_stack(cfn, names.stacks["network"], TEMPLATES["network"], {
        "BucketName": names.bucket, "StatusTableName": names.status_table,
    }, tags)
    network = stack_outputs(cfn, names.stacks["network"])

    data, digest = build_zip()
    code_key = upload(config, data, digest)
    log.append(f"lambda package: {len(data)} bytes, key {code_key}")

    email = budget_email(names, args.alert_email_from_budget) if args.alert_email_from_budget else ""
    log.append(f"alert email: {'configured from budget subscriber (redacted)' if email else 'none'}")
    log += deploy_stack(cfn, names.stacks["app"], TEMPLATES["app"], {
        "BucketName": names.bucket,
        "StatusTableName": names.status_table,
        "FunctionName": names.etl_function,
        "CodeS3Key": code_key,
        "SubnetIds": network["PrivateSubnetIds"],
        "SecurityGroupId": network["LambdaSecurityGroupId"],
        "DlqName": names.dlq,
        "AlertsTopicName": names.alerts_topic,
        "AlertEmail": email,
        "MemorySize": limits["lambda_memory_mb"],
        "TimeoutSeconds": limits["lambda_timeout_s"],
        "LogRetentionDays": limits["log_retention_days"],
        "MaxRawFileMb": limits["max_raw_file_mb"],
    }, tags, capabilities=["CAPABILITY_IAM"])
    app = stack_outputs(cfn, names.stacks["app"])

    log.append(configure_bucket_notification(names, app["FunctionArn"], config))
    log.append(ensure_credit_budget(names, email))

    for line in log:
        print(names.masked(line))
    append_evidence("deploy", [names.masked(line) for line in log])
    if email:
        print("\nACTION: confirm the SNS subscription email ('AWS Notification - Subscription Confirmation').")
    return 0


if __name__ == "__main__":
    sys.exit(main())
