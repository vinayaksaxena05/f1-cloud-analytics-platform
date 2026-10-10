"""Run the race ETL against the local data lake (no AWS).

Processes every raw manifest under local_lake/raw/<season>/, simulating the S3
event -> Lambda path with the same code. Safe to run repeatedly: unchanged
datasets are skipped by the status store.

    python scripts/ingest.py --target local
    python scripts/run_local_pipeline.py
"""

from __future__ import annotations

import argparse
import json
import sys

from _common import LOCAL_LAKE, LOCAL_STATUS, load_config, setup_logging

from etl import lake
from etl.pipeline import PipelineSettings, process_race
from etl.status import LocalStatusStore
from etl.storage import LocalStorage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--season", type=int, default=None)
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    season = args.season or config["project"]["season"]

    storage = LocalStorage(LOCAL_LAKE)
    status = LocalStatusStore(LOCAL_STATUS)
    settings = PipelineSettings(max_raw_bytes=config["limits"]["max_raw_file_mb"] * 1024 * 1024)
    manifests = [key for key in storage.list_keys(f"raw/{season}/") if lake.parse_manifest_key(key)]
    if not manifests:
        print(f"No manifests under {LOCAL_LAKE / 'raw' / str(season)}; run scripts/ingest.py first.")
        return 1

    outcomes = [process_race(storage, status, key, settings) for key in manifests]
    summary = {}
    for outcome in outcomes:
        summary[outcome.status] = summary.get(outcome.status, 0) + 1
    print(json.dumps({"summary": summary, "datasets": {o.dataset_id: f"{o.status} {o.reason}".strip()
                                                       for o in outcomes}}, indent=2))
    return 1 if summary.get("REJECTED") else 0


if __name__ == "__main__":
    sys.exit(main())
