"""Validate local F1 race folders and publish them to the raw zone.

Examples:
    # local data lake (no AWS), sample races
    python scripts/ingest.py --target local

    # full 2025 season from the reference project (read-only source) to S3
    python scripts/ingest.py --target s3 --source D:/Projects/formula1-data-analysis/data/raw \
        --races-csv sample_data/2025/races.csv --all
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from _common import LOCAL_LAKE, SAMPLE_DATA, Names, append_evidence, load_config, setup_logging

from etl.aws import client
from etl.ingest import ingest_race, load_calendar
from etl.storage import LocalStorage, S3Storage

logger = logging.getLogger("f1cap.ingest")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest F1 race CSVs into the raw zone.")
    parser.add_argument("--target", choices=["local", "s3"], default="local")
    parser.add_argument("--source", type=Path, default=SAMPLE_DATA,
                        help="Directory containing <season>/<race>/ folders")
    parser.add_argument("--races-csv", type=Path, default=SAMPLE_DATA / "2025" / "races.csv")
    parser.add_argument("--season", type=int, default=None)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--races", nargs="+", help="Race ids, e.g. abu_dhabi monaco")
    selection.add_argument("--all", action="store_true", help="Every race present in the source")
    args = parser.parse_args()
    setup_logging()

    config = load_config()
    season = args.season or config["project"]["season"]
    max_bytes = config["limits"]["max_raw_file_mb"] * 1024 * 1024
    season_dir = args.source / str(season)
    if not season_dir.is_dir():
        parser.error(f"source season folder not found: {season_dir}")

    calendar = load_calendar(args.races_csv)
    present = {race_id: entry for race_id, entry in calendar.items()
               if (season_dir / entry.source_folder).is_dir()}
    if args.races:
        unknown = sorted(set(args.races) - set(present))
        if unknown:
            parser.error(f"races not found in source/calendar: {unknown}")
        selected = {race_id: present[race_id] for race_id in args.races}
    else:
        selected = present
    undeclared = sorted(p.name for p in season_dir.iterdir()
                        if p.is_dir() and p.name not in {e.source_folder for e in calendar.values()})
    if undeclared:
        logger.warning("folders not in calendar are skipped", extra={"folders": undeclared})

    if args.target == "s3":
        names = Names(config)
        storage = S3Storage(names.bucket, client("s3", names.region))
        target_label = names.masked(storage.describe())
    else:
        storage = LocalStorage(LOCAL_LAKE)
        target_label = storage.describe()

    results = [ingest_race(storage, season_dir, season, entry, max_bytes)
               for _, entry in sorted(selected.items(), key=lambda item: item[1].round)]
    summary = {status: sum(1 for r in results if r.status == status)
               for status in ("uploaded", "unchanged", "rejected", "missing")}
    print(json.dumps({"target": target_label, "season": season, "summary": summary,
                      "problems": {r.race_id: r.errors for r in results if r.errors}}, indent=2))
    if args.target == "s3":
        append_evidence("ingest", [
            f"command: python scripts/ingest.py {' '.join(sys.argv[1:])}",
            f"target: {target_label}", f"summary: {summary}",
            *[f"{r.race_id}: {r.status} ({len(r.uploaded)} object(s) written)" for r in results],
        ])
    return 1 if summary["rejected"] or summary["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
