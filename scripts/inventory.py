"""Inventory of everything this project has created, plus pipeline status. Read-only.

Lists every resource in the project's CloudFormation stacks, every tagged
resource the Resource Groups Tagging API knows about, resources created outside
CloudFormation (bucket notification, budget), data-lake size and the latest
pipeline-run status per dataset.

    python scripts/inventory.py [--status-only]
"""

from __future__ import annotations

import argparse
import collections
import sys

from _cfn import stack_resources, stack_status
from _common import Names, append_evidence, load_config, setup_logging

from etl.aws import client
from etl.status import DynamoStatusStore


def pipeline_status(names: Names) -> list[str]:
    ddb = client("dynamodb", names.region)
    items = [DynamoStatusStore._from_attr({"M": item}) for page in ddb.get_paginator("scan").paginate(
        TableName=names.status_table) for item in page["Items"]]
    counts = collections.Counter(item["status"] for item in items)
    lines = [f"pipeline runs: {len(items)} datasets, {dict(sorted(counts.items()))}"]
    retried = sorted(i["dataset_id"] for i in items if i.get("attempts", 1) > 1)
    lines.append(f"datasets needing >1 attempt: {retried or 'none'}")
    durations = sorted(i["duration_ms"] for i in items if isinstance(i.get("duration_ms"), (int, float)))
    if durations:
        lines.append(f"ETL duration ms: min {durations[0]}, median {durations[len(durations) // 2]}, max {durations[-1]}")
    warned = sorted(i["dataset_id"] for i in items if i.get("quality_warnings"))
    lines.append(f"datasets with data-quality warnings: {len(warned)}")
    for item in sorted(items, key=lambda i: i["dataset_id"]):
        if item["status"] != "SUCCEEDED":
            lines.append(f"  {item['dataset_id']}: {item['status']} {item.get('errors', '')}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--status-only", action="store_true")
    args = parser.parse_args()
    setup_logging()
    names = Names(load_config())
    lines: list[str] = []

    if not args.status_only:
        cfn = client("cloudformation", names.region)
        for stack in names.stacks.values():
            status = stack_status(cfn, stack)
            lines.append(f"stack {stack}: {status or 'NOT DEPLOYED'}")
            if status:
                for r in stack_resources(cfn, stack):
                    lines.append(f"  {r['ResourceType']:<38} {r['LogicalResourceId']:<32} {r['ResourceStatus']}")
        tagging = client("resourcegroupstaggingapi", names.region)
        tagged = [m["ResourceARN"] for page in tagging.get_paginator("get_resources").paginate(
            TagFilters=[{"Key": "Project", "Values": [names.tags["Project"]]}]) for m in page["ResourceTagMappingList"]]
        lines.append(f"tagged resources (Project={names.tags['Project']}): {len(tagged)}")
        lines += [f"  {arn}" for arn in sorted(tagged)]
        lines.append("created outside CloudFormation: S3 bucket notification (deploy.py), "
                     f"budget '{names.credit_budget}' (deploy.py)")
        s3 = client("s3", names.region)
        sizes: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
        for page in s3.get_paginator("list_object_versions").paginate(Bucket=names.bucket):
            for version in page.get("Versions", []):
                zone = version["Key"].split("/", 1)[0] + ("" if version["IsLatest"] else " (noncurrent)")
                sizes[zone][0] += 1
                sizes[zone][1] += version["Size"]
        for zone, (count, size) in sorted(sizes.items()):
            lines.append(f"s3 {zone}: {count} object versions, {size / 1024:.0f} KiB")
        total = sum(size for _, size in sizes.values())
        lines.append(f"s3 total stored: {total / 1024 / 1024:.2f} MiB "
                     f"(~USD {total / 1024 ** 3 * 0.023:.5f}/month at USD 0.023/GB-month)")

    lines += pipeline_status(names)
    for line in lines:
        print(names.masked(line))
    append_evidence("inventory" + (" (status only)" if args.status_only else ""),
                    [names.masked(line) for line in lines])
    return 0


if __name__ == "__main__":
    sys.exit(main())
