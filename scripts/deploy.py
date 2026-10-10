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
import json
import subprocess
import sys

from botocore.exceptions import ClientError

from _cfn import TEMPLATES, deploy_stack, plan_stack, stack_outputs, stack_status
from _common import ROOT, Names, append_evidence, load_config, setup_logging
from package_lambda import artifact_key, build_zip, upload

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


def storage_params(names: Names, limits: dict) -> dict:
    return {"BucketName": names.bucket, "StatusTableName": names.status_table,
            "NoncurrentVersionDays": limits["noncurrent_version_days"],
            "StatusTableRcu": limits["status_table_rcu"], "StatusTableWcu": limits["status_table_wcu"]}


def network_params(names: Names) -> dict:
    return {"BucketName": names.bucket, "StatusTableName": names.status_table}


def app_params(names: Names, limits: dict, network: dict, code_key: str, email: str) -> dict:
    return {"BucketName": names.bucket, "StatusTableName": names.status_table, "FunctionName": names.etl_function,
            "CodeS3Key": code_key, "SubnetIds": network["PrivateSubnetIds"],
            "SecurityGroupId": network["LambdaSecurityGroupId"], "DlqName": names.dlq,
            "AlertsTopicName": names.alerts_topic, "AlertEmail": email, "MemorySize": limits["lambda_memory_mb"],
            "TimeoutSeconds": limits["lambda_timeout_s"], "LogRetentionDays": limits["log_retention_days"],
            "MaxRawFileMb": limits["max_raw_file_mb"]}


def plan(cfn, names: Names, config: dict, email: str, as_json: bool) -> int:
    """Read-only deployment plan: change sets are created, described and deleted."""
    limits = config["limits"]
    tags = names.tags
    changes = []
    changes += plan_stack(cfn, names.stacks["storage"], TEMPLATES["storage"], storage_params(names, limits), tags)
    changes += plan_stack(cfn, names.stacks["network"], TEMPLATES["network"], network_params(names), tags)
    lambda_change = None
    if stack_status(cfn, names.stacks["app"]):
        network = stack_outputs(cfn, names.stacks["network"])
        current = {p["ParameterKey"]: p.get("ParameterValue") for p in
                   cfn.describe_stacks(StackName=names.stacks["app"])["Stacks"][0].get("Parameters", [])}
        _, digest = build_zip()
        new_key = artifact_key(config, digest)
        if new_key != current.get("CodeS3Key"):
            lambda_change = {"from": current.get("CodeS3Key"), "to": new_key}
        # Plan infra with the currently deployed code key so a not-yet-uploaded
        # artifact doesn't mask (or fail) the infrastructure diff.
        changes += plan_stack(cfn, names.stacks["app"], TEMPLATES["app"],
                              app_params(names, limits, network, current.get("CodeS3Key", ""), email), tags,
                              capabilities=["CAPABILITY_IAM"])
    else:
        changes += [{"stack": names.stacks["app"], "action": "CreateStack", "resource": "(entire stack)",
                     "type": "", "replacement": ""}]
    s3 = client("s3", names.region)
    notification = s3.get_bucket_notification_configuration(Bucket=names.bucket).get("LambdaFunctionConfigurations", [])
    budget_ok = True
    try:
        client("budgets", "us-east-1").describe_budget(AccountId=names.account_id, BudgetName=names.credit_budget)
    except ClientError:
        budget_ok = False
    result = {
        "stack_changes": changes, "lambda_code_change": lambda_change,
        "bucket_notification": "present" if notification else "missing (will be configured)",
        "credit_budget": "present" if budget_ok else "missing (will be created)",
        "risky": [c for c in changes if c["action"] in {"Remove", "CreateStack"} or c["replacement"] in {"True", "Conditional"}],
    }
    result["has_changes"] = bool(changes or lambda_change or not notification or not budget_ok)
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        print("DEPLOYMENT PLAN (read-only)")
        for c in changes:
            print(f"  {c['stack']}: {c['action']} {c['resource']} ({c['type']}) replacement={c['replacement'] or '-'}")
        print(f"  lambda code: {'update ' + lambda_change['to'] if lambda_change else 'unchanged'}")
        print(f"  bucket notification: {result['bucket_notification']}")
        print(f"  credit budget: {result['credit_budget']}")
        print("  RESULT: " + ("changes pending" if result["has_changes"] else "nothing to deploy"))
    append_evidence("deploy plan (read-only)", [
        f"has_changes={result['has_changes']}", f"stack_changes={len(changes)}",
        f"lambda_code_change={'yes' if lambda_change else 'no'}", f"risky={len(result['risky'])}"])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy the F1 Cloud Analytics Platform.")
    parser.add_argument("--alert-email-from-budget", default="No-spend Budget",
                        help="Existing budget whose email subscriber receives alerts ('' to disable)")
    parser.add_argument("--skip-preflight", action="store_true")
    parser.add_argument("--plan", action="store_true", help="Show what would change; change nothing")
    parser.add_argument("--json", action="store_true", help="With --plan: machine-readable output")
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
    email = budget_email(names, args.alert_email_from_budget) if args.alert_email_from_budget else ""

    if args.plan:
        return plan(cfn, names, config, email, args.json)

    log += deploy_stack(cfn, names.stacks["storage"], TEMPLATES["storage"], storage_params(names, limits), tags)
    log += deploy_stack(cfn, names.stacks["network"], TEMPLATES["network"], network_params(names), tags)
    network = stack_outputs(cfn, names.stacks["network"])

    data, digest = build_zip()
    code_key = upload(config, data, digest)
    log.append(f"lambda package: {len(data)} bytes, key {code_key}")
    log.append(f"alert email: {'configured from budget subscriber (redacted)' if email else 'none'}")
    log += deploy_stack(cfn, names.stacks["app"], TEMPLATES["app"],
                        app_params(names, limits, network, code_key, email), tags, capabilities=["CAPABILITY_IAM"])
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
