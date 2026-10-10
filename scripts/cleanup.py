"""Safe teardown of everything this project created - and nothing else.

Default is a DRY RUN that prints the plan. To execute you must pass --execute and
--confirm <exact bucket name>. Data is kept unless --delete-data is also given.

Order (reverse of deploy):
  1. remove this project's S3 -> Lambda notification (only if it is ours)
  2. delete the app stack      (Lambda, role, DLQ, alarms, SNS, log group)
  3. delete the network stack  (VPC; waits for Lambda ENIs to be released)
  4. disable table deletion protection, delete the storage stack
     (the S3 bucket has DeletionPolicy: Retain and survives this step)
  5. --delete-data: delete every object version + delete marker, then the bucket
  6. delete the '<project>-credit-usage' budget (unless --keep-budget)

Only resources whose names come from config/project.toml are touched; stacks
are deleted by exact name, never by pattern.

    python scripts/cleanup.py                                   # plan only
    python scripts/cleanup.py --execute --confirm <bucket>      # infra, keep data
    python scripts/cleanup.py --execute --confirm <bucket> --delete-data
"""

from __future__ import annotations

import argparse
import sys

from botocore.exceptions import ClientError

from _cfn import stack_status
from _common import Names, append_evidence, load_config, setup_logging

from etl.aws import client


def delete_stack(cfn, name: str, lines: list[str]) -> None:
    if not stack_status(cfn, name):
        lines.append(f"stack {name}: not present")
        return
    cfn.delete_stack(StackName=name)
    # VPC Lambda ENIs can take a while to release; allow up to ~45 minutes.
    cfn.get_waiter("stack_delete_complete").wait(StackName=name, WaiterConfig={"Delay": 15, "MaxAttempts": 180})
    lines.append(f"stack {name}: deleted")


def empty_and_delete_bucket(names: Names, lines: list[str]) -> None:
    s3 = client("s3", names.region)
    try:
        s3.head_bucket(Bucket=names.bucket, ExpectedBucketOwner=names.account_id)
    except ClientError:
        lines.append("bucket: not present (or not owned by this account) - skipped")
        return
    deleted = 0
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=names.bucket):
        batch = [{"Key": v["Key"], "VersionId": v["VersionId"]}
                 for v in page.get("Versions", []) + page.get("DeleteMarkers", [])]
        for start in range(0, len(batch), 1000):
            chunk = batch[start:start + 1000]
            s3.delete_objects(Bucket=names.bucket, Delete={"Objects": chunk, "Quiet": True})
            deleted += len(chunk)
    s3.delete_bucket(Bucket=names.bucket, ExpectedBucketOwner=names.account_id)
    lines.append(f"bucket: {deleted} object versions/markers deleted, bucket deleted")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm", default="", help="Exact bucket name, required with --execute")
    parser.add_argument("--delete-data", action="store_true")
    parser.add_argument("--keep-budget", action="store_true")
    args = parser.parse_args()
    setup_logging()
    names = Names(load_config())

    plan = [
        f"remove S3 notification on {names.bucket} (if ours)",
        *[f"delete stack {names.stacks[layer]}" for layer in ("app", "network")],
        f"disable deletion protection on {names.status_table}; delete stack {names.stacks['storage']}",
        f"{'DELETE' if args.delete_data else 'KEEP'} bucket {names.bucket} and all object versions",
        f"{'keep' if args.keep_budget else 'delete'} budget {names.credit_budget}",
    ]
    print("Cleanup plan:\n  " + "\n  ".join(names.masked(step) for step in plan))
    if not args.execute:
        print("\nDry run only. Re-run with --execute --confirm <bucket name> to proceed.")
        return 0
    if args.confirm != names.bucket:
        print("Refusing: --confirm must equal the exact bucket name shown above (unmasked).")
        return 1

    lines: list[str] = ["command: python scripts/cleanup.py " + " ".join(
        a if a != args.confirm else "<bucket>" for a in sys.argv[1:])]
    s3 = client("s3", names.region)
    cfn = client("cloudformation", names.region)
    try:
        config = s3.get_bucket_notification_configuration(Bucket=names.bucket)
        ours = [c for c in config.get("LambdaFunctionConfigurations", []) if c.get("Id") == "f1cap-raw-manifest-to-etl"]
        others = [c for c in config.get("LambdaFunctionConfigurations", []) if c.get("Id") != "f1cap-raw-manifest-to-etl"]
        if ours and not others and not config.get("QueueConfigurations") and not config.get("TopicConfigurations"):
            s3.put_bucket_notification_configuration(Bucket=names.bucket, NotificationConfiguration={})
            lines.append("bucket notification: removed")
        else:
            lines.append("bucket notification: none of ours / foreign config present - left unchanged")
    except ClientError as exc:
        lines.append(f"bucket notification: skipped ({exc.response['Error']['Code']})")

    delete_stack(cfn, names.stacks["app"], lines)
    delete_stack(cfn, names.stacks["network"], lines)
    try:
        client("dynamodb", names.region).update_table(TableName=names.status_table, DeletionProtectionEnabled=False)
        client("dynamodb", names.region).get_waiter("table_exists").wait(TableName=names.status_table)
        lines.append("status table: deletion protection disabled")
    except ClientError as exc:
        lines.append(f"status table: {exc.response['Error']['Code']}")
    delete_stack(cfn, names.stacks["storage"], lines)
    if args.delete_data:
        empty_and_delete_bucket(names, lines)
    else:
        lines.append("bucket: retained (data kept; pass --delete-data to remove)")
    if not args.keep_budget:
        try:
            client("budgets", "us-east-1").delete_budget(AccountId=names.account_id, BudgetName=names.credit_budget)
            lines.append(f"budget {names.credit_budget}: deleted")
        except ClientError as exc:
            lines.append(f"budget {names.credit_budget}: {exc.response['Error']['Code']}")

    print("\n".join(names.masked(line) for line in lines))
    append_evidence("cleanup", [names.masked(line) for line in lines])
    return 0


if __name__ == "__main__":
    sys.exit(main())
