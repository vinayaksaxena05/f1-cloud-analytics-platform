"""Build the Lambda deployment package (deterministic zip) and optionally upload it.

The package contains only stdlib-based project code (boto3 is provided by the
Lambda runtime), so it stays a few tens of KB. The zip is byte-reproducible
(sorted entries, fixed timestamps), so its SHA-256 identifies the code version
and is used in the artifact key: re-uploading unchanged code is a no-op.

    python scripts/package_lambda.py            # build only -> build/
    python scripts/package_lambda.py --upload   # build + upload to artifacts/lambda/
"""

from __future__ import annotations

import argparse
import hashlib
import io
import sys
import zipfile
from pathlib import Path

from _common import ROOT, Names, load_config, setup_logging

BUILD_DIR = ROOT / "build"
# Modules that must never ship to Lambda (heavy dependencies / local-only tools).
EXCLUDED = {"etl/telemetry.py"}
FIXED_DATE = (2025, 1, 1, 0, 0, 0)


def package_files() -> list[Path]:
    files = sorted((ROOT / "etl").glob("*.py")) + [ROOT / "app" / "__init__.py", ROOT / "app" / "lambda_handler.py"]
    return [path for path in files if path.relative_to(ROOT).as_posix() not in EXCLUDED]


def build_zip() -> tuple[bytes, str]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in package_files():
            info = zipfile.ZipInfo(path.relative_to(ROOT).as_posix(), date_time=FIXED_DATE)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            # Normalise line endings so Windows checkouts produce the same artifact.
            archive.writestr(info, path.read_bytes().replace(b"\r\n", b"\n"))
    data = buffer.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def artifact_key(config: dict, digest: str) -> str:
    prefix = config["lake"]["artifacts_prefix"]
    function = config["resources"]["etl_function"]
    return f"{prefix}/lambda/{function}-{digest[:16]}.zip"


def upload(config: dict, data: bytes, digest: str) -> str:
    from etl.aws import client
    from etl.storage import S3Storage

    names = Names(config)
    key = artifact_key(config, digest)
    storage = S3Storage(names.bucket, client("s3", names.region))
    written = storage.put(key, data, content_type="application/zip")
    print(f"{'uploaded' if written else 'unchanged'}: s3://{names.masked(names.bucket)}/{key}")
    return key


def main() -> int:
    parser = argparse.ArgumentParser(description="Build (and upload) the ETL Lambda package.")
    parser.add_argument("--upload", action="store_true")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    data, digest = build_zip()
    BUILD_DIR.mkdir(exist_ok=True)
    out = BUILD_DIR / f"{config['resources']['etl_function']}.zip"
    out.write_bytes(data)
    print(f"built {out.relative_to(ROOT)}: {len(data)} bytes, {len(package_files())} files, sha256 {digest[:16]}")
    if args.upload:
        upload(config, data, digest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
