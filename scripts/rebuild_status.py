"""Disaster recovery: rebuild the DynamoDB status table from S3 run markers.

Every successful run writes processed/<season>/<race>/_SUCCESS.json containing
its fingerprint, outputs and stats. If the status table is lost or corrupted
(e.g. deleted, recreated empty by redeploying the storage stack), this script
restores one SUCCEEDED item per dataset so duplicate events stay no-ops and the
pipeline does not reprocess everything.

    python scripts/rebuild_status.py            # dry run: show what would be written
    python scripts/rebuild_status.py --apply    # write items that are missing
"""

from __future__ import annotations

import argparse
import json
import sys

from _common import Names, append_evidence, load_config, setup_logging

from etl.aws import client
from etl.status import SUCCEEDED, DynamoStatusStore
from etl.storage import S3Storage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--overwrite", action="store_true", help="Replace items that already exist")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    season = args.season or config["project"]["season"]
    storage = S3Storage(names.bucket, client("s3", names.region))
    ddb = client("dynamodb", names.region)
    store = DynamoStatusStore(names.status_table, ddb)

    markers = [k for k in storage.list_keys(f"processed/{season}/") if k.endswith("/_SUCCESS.json")]
    lines = [f"run markers found: {len(markers)}"]
    written = 0
    for key in markers:
        marker = json.loads(storage.get(key))
        dataset_id = marker["dataset_id"]
        existing = store.get(dataset_id)
        if existing and not args.overwrite:
            lines.append(f"{dataset_id}: exists ({existing['status']}), kept")
            continue
        item = {
            "dataset_id": dataset_id, "status": SUCCEEDED, "input_fingerprint": marker["input_fingerprint"],
            "run_id": marker["run_id"], "finished_at": marker["completed_at"], "updated_at": marker["completed_at"],
            "outputs": marker["outputs"], "stats": marker["stats"], "attempts": 1,
            "restored_from": key,
        }
        lines.append(f"{dataset_id}: {'restored' if args.apply else 'would restore'} from {key}")
        if args.apply:
            ddb.put_item(TableName=names.status_table,
                         Item={k: DynamoStatusStore._to_attr(v) for k, v in item.items()})
            written += 1
    lines.append(f"items written: {written}{'' if args.apply else ' (dry run)'}")
    print("\n".join(lines))
    if args.apply:
        append_evidence("rebuild status", lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
