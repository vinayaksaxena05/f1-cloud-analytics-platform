"""Build the APEX frontend in hosted mode and release it to the private site bucket.

Release model (versioned, repeatable, reversible):
 1. ``npm run build`` with VITE_APEX_HOSTED=1 into frontend/dist-hosted/
 2. hashed assets are uploaded first (immutable, cached for a year, never deleted),
 3. ``releases/<release-id>/index.html`` is stored, then ``index.html`` is replaced
    (no-cache), so a release becomes visible atomically and old assets stay valid,
 4. ``/index.html`` and ``/`` are invalidated (well inside 1,000 free paths/month),
 5. ``releases/history.json`` records every release.

    python scripts/deploy_site.py                  # build + release
    python scripts/deploy_site.py --list           # show releases
    python scripts/deploy_site.py --rollback <id>  # re-point index.html to an earlier release
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from _common import ROOT, Names, append_evidence, load_config, setup_logging
from _cfn import stack_outputs

from etl.aws import client
from etl.storage import S3Storage

FRONTEND = ROOT / "frontend"
OUT_DIR = FRONTEND / "dist-hosted"
IMMUTABLE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/woff", ".woff")
mimetypes.add_type("application/javascript", ".js")


def git_release_id() -> str:
    sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"{stamp}-{sha or 'nogit'}{'-dirty' if dirty else ''}"


def build() -> None:
    npm = "npm.cmd" if os.name == "nt" else "npm"
    env = {**os.environ, "VITE_APEX_HOSTED": "1"}
    subprocess.run([npm, "run", "build", "--", "--outDir", "dist-hosted", "--emptyOutDir"], cwd=FRONTEND, env=env,
                   check=True)


def invalidate(distribution_id: str | None, paths: list[str]) -> str:
    if not distribution_id:
        return "not needed (lambda-url edge mode: no CDN cache; index.html is no-cache)"
    response = client("cloudfront").create_invalidation(DistributionId=distribution_id, InvalidationBatch={
        "Paths": {"Quantity": len(paths), "Items": paths}, "CallerReference": f"f1cap-{time.time_ns()}"})
    return response["Invalidation"]["Id"]


def history(site: S3Storage) -> list[dict]:
    try:
        return json.loads(site.get("releases/history.json"))
    except Exception:  # noqa: BLE001 - first release
        return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rollback", metavar="RELEASE_ID")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    names = Names(config)
    outputs = stack_outputs(client("cloudformation", names.region), config["hosting"]["stack"])
    site = S3Storage(outputs["SiteBucketName"], client("s3", names.region))
    releases = history(site)

    if args.list:
        for release in releases:
            print(f"{release['release_id']}  {release['released_at']}  {release.get('note', '')}")
        return 0

    if args.rollback:
        if not any(r["release_id"] == args.rollback for r in releases):
            print(f"unknown release {args.rollback}; see --list")
            return 1
        index = site.get(f"releases/{args.rollback}/index.html")
        site.put("index.html", index, "text/html; charset=utf-8", NO_CACHE)
        inv = invalidate(outputs.get("DistributionId"), ["/index.html", "/"])
        releases.append({"release_id": args.rollback, "released_at": datetime.now(timezone.utc).isoformat(),
                         "note": "rollback"})
        site.put("releases/history.json", json.dumps(releases, indent=2).encode(), "application/json", NO_CACHE)
        lines = [f"rolled back to {args.rollback}", f"invalidation {inv}"]
        print("\n".join(lines))
        append_evidence("site rollback", lines)
        return 0

    if not args.skip_build:
        build()
    release_id = git_release_id()
    assets = sorted(p for p in OUT_DIR.rglob("*") if p.is_file() and p.name != "index.html")
    uploaded = 0
    for path in assets:
        key = path.relative_to(OUT_DIR).as_posix()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        uploaded += site.put(key, path.read_bytes(), content_type, IMMUTABLE if key.startswith("assets/") else NO_CACHE)
    index = (OUT_DIR / "index.html").read_bytes()
    site.put(f"releases/{release_id}/index.html", index, "text/html; charset=utf-8", NO_CACHE)
    changed = site.put("index.html", index, "text/html; charset=utf-8", NO_CACHE)
    inv = invalidate(outputs.get("DistributionId"), ["/index.html", "/"]) if changed else "not needed"
    releases.append({"release_id": release_id, "released_at": datetime.now(timezone.utc).isoformat(),
                     "assets": len(assets), "note": "release"})
    site.put("releases/history.json", json.dumps(releases, indent=2).encode(), "application/json", NO_CACHE)
    lines = [f"release {release_id}", f"{len(assets)} assets ({uploaded} new)", f"index.html changed={changed}",
             f"invalidation {inv}", f"url {outputs['SiteUrl']}"]
    print("\n".join(lines))
    append_evidence("site release", lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
