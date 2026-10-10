"""Disaster-recovery drill on ONE object and ONE status item (live, self-restoring).

Drill 1 - accidental object deletion:
  delete a curated object -> confirm it is gone -> remove the delete marker ->
  confirm the object is back with the identical SHA-256.
Drill 2 - metadata loss:
  delete one DynamoDB status item -> rebuild it from the S3 _SUCCESS.json marker ->
  confirm the fingerprint matches and a duplicate event is still a no-op.

Cost: ~10 S3 requests and a few free-tier DynamoDB/Lambda calls.

    python scripts/dr_drill.py
"""

from __future__ import annotations

import json
import subprocess
import sys

from botocore.exceptions import ClientError

from _common import ROOT, Names, append_evidence, load_config, setup_logging

from etl.aws import client
from etl.storage import sha256_hex

DRILL_KEY = "curated/2025/race_conditions/race_id=abu_dhabi/data.csv"
DRILL_DATASET = "2025/abu_dhabi"


def drill_object_restore(names: Names, lines: list[str]) -> bool:
    s3 = client("s3", names.region)
    original = s3.get_object(Bucket=names.bucket, Key=DRILL_KEY)["Body"].read()
    digest = sha256_hex(original)
    marker = s3.delete_object(Bucket=names.bucket, Key=DRILL_KEY)
    marker_id = marker.get("VersionId")
    try:
        s3.head_object(Bucket=names.bucket, Key=DRILL_KEY)
        gone = False
    except ClientError as exc:
        gone = exc.response["Error"]["Code"] in {"404", "NoSuchKey"}
    lines.append(f"object deleted: delete marker {'created' if marker.get('DeleteMarker') else 'MISSING'}, "
                 f"GET now {'404 (gone)' if gone else 'still visible'}")
    s3.delete_object(Bucket=names.bucket, Key=DRILL_KEY, VersionId=marker_id)  # remove the marker
    restored = s3.get_object(Bucket=names.bucket, Key=DRILL_KEY)["Body"].read()
    same = sha256_hex(restored) == digest
    lines.append(f"delete marker removed: object restored, sha256 {'IDENTICAL' if same else 'DIFFERENT'} "
                 f"({digest[:16]})")
    return gone and same


def drill_status_rebuild(names: Names, lines: list[str]) -> bool:
    ddb = client("dynamodb", names.region)
    key = {"dataset_id": {"S": DRILL_DATASET}}
    before = ddb.get_item(TableName=names.status_table, Key=key, ConsistentRead=True)["Item"]
    fingerprint = before["input_fingerprint"]["S"]
    ddb.delete_item(TableName=names.status_table, Key=key)
    missing = "Item" not in ddb.get_item(TableName=names.status_table, Key=key, ConsistentRead=True)
    lines.append(f"status item {DRILL_DATASET} deleted: {'confirmed missing' if missing else 'STILL PRESENT'}")
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "rebuild_status.py"), "--apply"],
                            capture_output=True, text=True)
    restored_line = [l for l in result.stdout.splitlines() if l.startswith(DRILL_DATASET)]
    lines.append(f"rebuild_status.py --apply: {restored_line[0] if restored_line else result.stdout[-200:]}")
    after = ddb.get_item(TableName=names.status_table, Key=key, ConsistentRead=True).get("Item", {})
    same = after.get("input_fingerprint", {}).get("S") == fingerprint and after.get("status", {}).get("S") == "SUCCEEDED"
    lines.append(f"restored item: status {after.get('status', {}).get('S')}, fingerprint "
                 f"{'MATCHES' if same else 'DIFFERS'}")
    response = client("lambda", names.region).invoke(
        FunctionName=names.etl_function, InvocationType="RequestResponse",
        Payload=json.dumps({"manifest_keys": ["raw/2025/abu_dhabi/_manifest.json"]}).encode())
    outcome = json.loads(response["Payload"].read())["processed"][0]
    duplicate = outcome["reason"] == "duplicate"
    lines.append(f"duplicate event after restore: {outcome['status']} / {outcome['reason']}")
    return missing and same and duplicate


def main() -> int:
    setup_logging()
    names = Names(load_config())
    lines = ["command: python scripts/dr_drill.py"]
    ok = drill_object_restore(names, lines)
    ok &= drill_status_rebuild(names, lines)
    lines.append(f"DR DRILL {'PASS' if ok else 'FAIL'}")
    print("\n".join(lines))
    append_evidence(f"DR drill ({'PASS' if ok else 'FAIL'})", [names.masked(l) for l in lines])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
