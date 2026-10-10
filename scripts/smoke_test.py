"""Live smoke test of the deployed pipeline (small, bounded, a few dozen S3 requests).

1. ingest one sample race to S3 (manifest upload triggers the Lambda via S3 event)
2. poll the DynamoDB status item until SUCCEEDED / REJECTED / timeout
3. verify every curated object exists and has the expected header
4. invoke the Lambda synchronously with the same manifest -> must be SKIPPED/duplicate
5. (--malformed) upload a deliberately broken dataset -> must be REJECTED, no curated output

    python scripts/smoke_test.py [--race abu_dhabi] [--malformed]
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from _common import SAMPLE_DATA, Names, append_evidence, load_config, setup_logging

from etl import lake
from etl.aws import client
from etl.ingest import ingest_race, load_calendar
from etl.schemas import CURATED_SCHEMAS
from etl.storage import S3Storage, sha256_hex

MALFORMED_RACE = "zz_smoke_malformed"


def wait_for_status(names: Names, dataset_id: str, fingerprint: str, timeout_s: int = 180) -> dict:
    ddb = client("dynamodb", names.region)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        item = ddb.get_item(TableName=names.status_table, Key={"dataset_id": {"S": dataset_id}},
                            ConsistentRead=True).get("Item")
        if item and item.get("input_fingerprint", {}).get("S") == fingerprint \
                and item["status"]["S"] in {"SUCCEEDED", "REJECTED", "FAILED"}:
            return {k: list(v.values())[0] for k, v in item.items()}
        time.sleep(5)
    raise TimeoutError(f"{dataset_id} did not finish within {timeout_s}s")


def run_happy_path(names: Names, storage: S3Storage, race_id: str, lines: list[str]) -> bool:
    calendar = load_calendar(SAMPLE_DATA / "2025" / "races.csv")
    started = time.time()
    result = ingest_race(storage, SAMPLE_DATA / "2025", 2025, calendar[race_id], 20 * 1024 * 1024)
    manifest = lake.Manifest.from_json(storage.get(lake.manifest_key(2025, race_id)))
    lines.append(f"ingest {race_id}: {result.status}, {len(result.uploaded)} object(s) written")

    item = wait_for_status(names, manifest.dataset_id, manifest.fingerprint())
    timing = (f"after {time.time() - started:.0f}s" if result.uploaded
              else "(input unchanged: status from an earlier run)")
    lines.append(f"status {manifest.dataset_id}: {item['status']} {timing} "
                 f"(attempts={item.get('attempts')}, rows_in={item.get('rows_in')}, "
                 f"duration_ms={item.get('duration_ms')})")
    ok = item["status"] == "SUCCEEDED"

    for dataset, columns in CURATED_SCHEMAS.items():
        key = lake.curated_key(2025, dataset, race_id)
        header = storage.get(key).split(b"\n", 1)[0].decode()
        good = tuple(header.split(",")) == columns
        ok &= good
        lines.append(f"curated {dataset}: {'OK' if good else 'SCHEMA MISMATCH'}")

    response = client("lambda", names.region).invoke(
        FunctionName=names.etl_function, InvocationType="RequestResponse",
        Payload=json.dumps({"manifest_keys": [lake.manifest_key(2025, race_id)]}).encode(),
    )
    payload = json.loads(response["Payload"].read())
    outcome = payload.get("processed", [{}])[0]
    duplicate_ok = outcome.get("status") == "SKIPPED" and outcome.get("reason") == "duplicate"
    lines.append(f"duplicate invoke: {outcome.get('status')} / {outcome.get('reason')} "
                 f"-> {'OK' if duplicate_ok else 'UNEXPECTED'}")
    return ok and duplicate_ok


def run_malformed(names: Names, storage: S3Storage, lines: list[str]) -> bool:
    """Upload a schema-drifted copy of a sample race under a test race id."""
    source = SAMPLE_DATA / "2025" / "abu_dhabi"
    files = {}
    for name in ("laps.csv", "results.csv", "weather.csv"):
        data = (source / name).read_bytes()
        if name == "laps.csv":
            data = data.replace(b"LapTime,", b"Lap_Time,", 1)  # simulated upstream schema drift
        storage.put(lake.raw_key(2025, MALFORMED_RACE, name), data)
        files[name] = {"sha256": sha256_hex(data), "bytes": len(data), "rows": 0}
    manifest = lake.Manifest(2025, MALFORMED_RACE, 99, "2025-12-31", files, {"tool": "smoke_test"})
    storage.put(lake.manifest_key(2025, MALFORMED_RACE), manifest.to_json(), "application/json")
    item = wait_for_status(names, manifest.dataset_id, manifest.fingerprint())
    curated = storage.list_keys(f"curated/2025/race_results/race_id={MALFORMED_RACE}/")
    rejections = storage.list_keys(f"processed/2025/_rejections/{MALFORMED_RACE}/")
    ok = item["status"] == "REJECTED" and not curated and bool(rejections)
    lines.append(f"malformed dataset: status {item['status']}, curated outputs {len(curated)}, "
                 f"rejection reports {len(rejections)} -> {'OK' if ok else 'UNEXPECTED'}")
    return ok


def cleanup_malformed(names: Names, storage: S3Storage, lines: list[str]) -> None:
    """Delete only the test dataset's objects and status item (never anything else).

    With versioning on, deletes create delete markers; the noncurrent versions are
    removed by the lifecycle rule after the configured number of days.
    """
    prefixes = [f"raw/2025/{MALFORMED_RACE}/", f"processed/2025/_rejections/{MALFORMED_RACE}/"]
    keys = [key for prefix in prefixes for key in storage.list_keys(prefix)]
    if any(MALFORMED_RACE not in key for key in keys):  # defensive: scope check
        raise RuntimeError("cleanup scope violation")
    s3 = client("s3", names.region)
    for key in keys:
        s3.delete_object(Bucket=names.bucket, Key=key)
    client("dynamodb", names.region).delete_item(
        TableName=names.status_table, Key={"dataset_id": {"S": f"2025/{MALFORMED_RACE}"}})
    lines.append(f"cleanup: deleted {len(keys)} test object(s) and the test status item")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--race", default="abu_dhabi", choices=["abu_dhabi", "monaco", "australian"])
    parser.add_argument("--malformed", action="store_true", help="Also test rejection of a broken dataset")
    parser.add_argument("--cleanup", action="store_true", help="Delete the malformed test dataset afterwards")
    args = parser.parse_args()
    setup_logging()
    names = Names(load_config())
    storage = S3Storage(names.bucket, client("s3", names.region))
    lines = [f"command: python scripts/smoke_test.py {' '.join(sys.argv[1:])}"]

    ok = run_happy_path(names, storage, args.race, lines)
    if args.malformed:
        ok &= run_malformed(names, storage, lines)
        if args.cleanup:
            cleanup_malformed(names, storage, lines)

    verdict = "PASS" if ok else "FAIL"
    lines.append(f"SMOKE TEST {verdict}")
    print("\n".join(lines))
    append_evidence(f"smoke test ({verdict})", [names.masked(line) for line in lines])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
