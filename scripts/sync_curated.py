"""Mirror the curated zone from S3 to data_cache/ for local DuckDB analytics.

Incremental: objects whose SHA-256 (stored as S3 metadata) matches the local
copy are not downloaded again. Only curated/<season>/ is fetched (~200 KiB).

    python scripts/sync_curated.py
"""

from __future__ import annotations

import argparse
import sys

from _common import ROOT, Names, load_config, setup_logging

from etl.aws import client
from etl.storage import LocalStorage, S3Storage

CACHE = ROOT / "data_cache"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--season", type=int, default=None)
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    season = args.season or config["project"]["season"]

    remote = S3Storage(names.bucket, client("s3", names.region))
    local = LocalStorage(CACHE)
    keys = remote.list_keys(f"{config['lake']['curated_prefix']}/{season}/")
    downloaded = 0
    for key in keys:
        if local.sha256_of(key) == remote.sha256_of(key):
            continue
        local.put(key, remote.get(key))
        downloaded += 1
    print(f"curated objects: {len(keys)}, downloaded {downloaded}, up to date {len(keys) - downloaded} -> {CACHE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
