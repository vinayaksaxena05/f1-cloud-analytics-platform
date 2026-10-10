"""Compute driving-style metrics from local telemetry and publish the curated result.

Raw telemetry stays on the local disk (see etl/telemetry.py for why); only the
~2 KB curated CSV per race is written to the data lake.

    python scripts/process_telemetry.py --races abu_dhabi monaco --target s3 \
        --source D:/Projects/formula1-data-analysis/data/raw
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

from _common import LOCAL_LAKE, SAMPLE_DATA, Names, append_evidence, load_config, setup_logging

from etl import lake
from etl.aws import client
from etl.ingest import load_calendar
from etl.schemas import DRIVING_STYLE_SCHEMA
from etl.storage import LocalStorage, S3Storage
from etl.telemetry import build_driving_style
from etl.transform import RaceContext
from etl.validation import DataValidationError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--races", nargs="+", required=True)
    parser.add_argument("--source", type=Path, required=True, help="Directory with <season>/<race>/telemetry/")
    parser.add_argument("--target", choices=["local", "s3"], default="local")
    parser.add_argument("--races-csv", type=Path, default=SAMPLE_DATA / "2025" / "races.csv")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    season = config["project"]["season"]
    calendar = load_calendar(args.races_csv)

    if args.target == "s3":
        names = Names(config)
        storage = S3Storage(names.bucket, client("s3", names.region))
    else:
        storage = LocalStorage(LOCAL_LAKE)

    lines = [f"command: python scripts/process_telemetry.py {' '.join(sys.argv[1:])}"]
    failed = False
    for race_id in args.races:
        entry = calendar[race_id]
        folder = args.source / str(season) / entry.source_folder
        with (folder / "results.csv").open(encoding="utf-8", newline="") as handle:
            known = {row["Abbreviation"] for row in csv.DictReader(handle)}
        started = time.monotonic()
        size_mb = sum(p.stat().st_size for p in (folder / "telemetry").glob("*.csv")) / 1024 / 1024
        try:
            rows = build_driving_style(folder / "telemetry", RaceContext(season, entry.round, race_id), known)
        except DataValidationError as exc:
            lines.append(f"{race_id}: REJECTED {exc} {exc.errors[:3]}")
            failed = True
            continue
        written = storage.put(lake.curated_key(season, "driving_style", race_id),
                              lake.rows_to_csv(rows, DRIVING_STYLE_SCHEMA))
        lines.append(f"{race_id}: {len(rows)} drivers from {size_mb:.0f} MiB telemetry in "
                     f"{time.monotonic() - started:.1f}s; curated output {'written' if written else 'unchanged'}")
    print("\n".join(lines))
    if args.target == "s3":
        append_evidence("telemetry processing", lines)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
