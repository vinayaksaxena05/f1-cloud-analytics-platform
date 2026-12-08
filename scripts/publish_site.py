"""Publish a season's static API to the hosted site (used for the protected 2025 baseline).

For 2025 the curated data already exists in S3 (processed by the deployed ETL);
this script only *reads* it, validates the season across races, writes the static
JSON under data/v1/2025/ in the site bucket, and registers the season as
AVAILABLE in the job registry. It never rewrites existing 2025 lake objects.

Optionally (--telemetry-source) it adds one new derived dataset for 2025: the
fastest representative lap per driver per race, cut from the 5.7 GB LOCAL
telemetry (~25 KB per trace). Raw telemetry is never uploaded.

    python scripts/publish_site.py --season 2025 --telemetry-source ../formula1-data-analysis/data/raw
    python scripts/publish_site.py --season 2024        # republish a worker-processed season
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from _common import ROOT, SAMPLE_DATA, Names, append_evidence, load_config, setup_logging
from _cfn import stack_outputs

from app.apex_api.data import load_calendar
from app.publish import publish_from_lake
from etl import lake
from etl.aws import client
from etl.jobs import JobStore, SeasonPolicy, scan_race_runs
from etl.storage import S3Storage

TRACE_POINTS = 900


def publish_local_telemetry(storage: S3Storage, season: int, source: Path, calendar_csv: Path) -> list[str]:
    from etl.telemetry import fastest_laps, lap_trace

    from concurrent.futures import ThreadPoolExecutor

    lines = []
    pool = ThreadPoolExecutor(max_workers=8)  # uploads in parallel; traces are cut locally in sequence
    pending = []
    for race in sorted(load_calendar(calendar_csv).values(), key=lambda r: r.round):
        folder = source / str(season) / race.source_folder
        if not (folder / "telemetry").is_dir():
            lines.append(f"{race.race_id}: no local telemetry")
            continue
        published: dict[str, list[int]] = {}
        for driver, lap in fastest_laps(folder / "laps.csv").items():
            telemetry = folder / "telemetry" / f"{driver}.csv"
            if not telemetry.is_file():
                continue
            trace = lap_trace(folder / "laps.csv", telemetry, race.race_id, driver, lap, TRACE_POINTS)
            if trace is not None:
                pending.append(pool.submit(storage.put, lake.telemetry_lap_key(season, race.race_id, driver, lap),
                                           json.dumps(trace, separators=(",", ":")).encode(), "application/json"))
                published[driver] = [lap]
        pending.append(pool.submit(storage.put, lake.telemetry_index_key(season, race.race_id), json.dumps(
            {"drivers": published, "selection": "fastest representative lap per driver", "max_points": TRACE_POINTS,
             "source": "local telemetry (reference project extraction)"}, sort_keys=True).encode(), "application/json"))
        lines.append(f"{race.race_id}: {len(published)} lap traces")
    pool.shutdown(wait=True)
    for future in pending:
        future.result()  # surface any upload error
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--telemetry-source", type=Path, default=None)
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    season = args.season or int(config["project"]["season"])
    policy = SeasonPolicy.from_config(config)
    policy.validate(season)
    s3, ddb = client("s3", names.region), client("dynamodb", names.region)
    outputs = stack_outputs(client("cloudformation", names.region), config["hosting"]["stack"])
    lake_storage = S3Storage(names.bucket, s3)
    site = S3Storage(outputs["SiteBucketName"], s3)
    fallback = SAMPLE_DATA / str(season) / "races.csv"
    lines = [f"command: python scripts/publish_site.py {' '.join(sys.argv[1:])}"]

    if args.telemetry_source:
        lines += publish_local_telemetry(lake_storage, season, args.telemetry_source.resolve(), fallback)

    runs = scan_race_runs(ddb, names.status_table)
    result = publish_from_lake(season, s3, names.bucket, lake_storage, site, runs, ROOT / ".apex" / "publish",
                               config["seasons"]["pipeline_version"], fallback if fallback.is_file() else None)
    validation, report = result["validation"], result["publish"]
    lines.append(f"published {report['files']} files ({report['written']} written, {report['bytes'] / 1024:.0f} KiB), "
                 f"{report['races']} races, {report['telemetry_laps']} lap traces")
    lines.append(f"validation: {validation['passed']} pass, {validation['warnings']} warn, "
                 f"{validation['failures']} fail")
    for check in validation["checks"]:
        lines.append(f"  [{check['status']}] {check['name']}: {check['detail'][:160]}")
    if season in policy.protected:
        expected = len(load_calendar(fallback)) if fallback.is_file() else report["races"]
        JobStore(names.status_table, ddb, policy).mark_season_available(
            season, report["races"], expected,
            {k: validation[k] for k in ("passed", "warnings", "failures")},
            "verified baseline processed by the deployed ETL; protected from reprocessing")
        lines.append(f"season#{season} registered AVAILABLE (protected)")
    print("\n".join(lines))
    append_evidence(f"publish season {season}", [names.masked(line) for line in lines])
    return 0 if validation["failures"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
