"""Build the Lambda deployment packages (deterministic zips) and optionally upload them.

Three bundles:

* ``etl``    - the race ETL (stdlib-only project code; boto3 comes from the runtime).
* ``api``    - the hosted APEX API (stdlib + boto3 only).
* ``worker`` - the season worker: project code plus FastF1/pandas/DuckDB as Linux
  arm64 wheels, pruned of modules a full session load never imports, and checked
  against Lambda's 250 MiB unzipped limit.

Zips are byte-reproducible (sorted entries, fixed timestamps), so the SHA-256
identifies the code version and is part of the artifact key: re-uploading
unchanged code is a no-op.

    python scripts/package_lambda.py                    # etl bundle -> build/
    python scripts/package_lambda.py --bundle worker    # needs pip + network the first time
    python scripts/package_lambda.py --bundle api --upload
"""

from __future__ import annotations

import argparse
import hashlib
import io
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from _common import ROOT, Names, load_config, setup_logging

BUILD_DIR = ROOT / "build"
# Modules that must never ship in the ETL package (heavy dependencies / local-only tools).
EXCLUDED = {"etl/telemetry.py", "etl/extract.py", "etl/jobs.py"}
FIXED_DATE = (2025, 1, 1, 0, 0, 0)
LAMBDA_UNZIPPED_LIMIT = 262_144_000  # 250 MiB, function code + layers
MULTIPART_THRESHOLD = 16 * 1024 * 1024

API_FILES = ["app/__init__.py", "app/hosted_api.py", "app/apex_api/__init__.py", "app/apex_api/errors.py",
             "app/apex_api/cloud_ops.py", "etl/__init__.py", "etl/aws.py", "etl/jobs.py", "etl/observability.py",
             "etl/retry.py", "etl/status.py"]
WORKER_APP_FILES = ["app/__init__.py", "app/analytics.py", "app/sql/analytics_views.sql", "app/publish.py",
                    "app/season_validation.py", "app/season_worker.py", "app/worker_handler.py",
                    "app/apex_api/__init__.py", "app/apex_api/data.py", "app/apex_api/errors.py",
                    "app/apex_api/mirror.py", "app/apex_api/service.py"]
WORKER_REQUIREMENTS = ROOT / "requirements-worker.txt"
WORKER_DEPS = BUILD_DIR / "worker-deps"
# Verified unnecessary for session.load(laps, telemetry, weather) + get_telemetry():
# the full load was run with these imports blocked (docs/ec2-worker.md).
PRUNED_TOP_LEVEL = {
    "matplotlib", "mpl_toolkits", "fontTools", "PIL", "pillow.libs", "kiwisolver", "contourpy", "cycler",
    "pyparsing", "timple", "signalrcore", "websockets", "cryptography", "cffi", "pycparser", "_cffi_backend",
    "pydantic", "pydantic_core", "annotated_types", "typing_inspection", "jwt", "bin", "share",
    "adbc_driver_duckdb", "duckdb-stubs", "pylab",
}
PRUNED_DIST_PREFIXES = ("matplotlib-", "fonttools-", "pillow-", "kiwisolver-", "contourpy-", "cycler-",
                        "pyparsing-", "timple-", "signalrcore-", "websockets-", "cryptography-", "cffi-",
                        "pycparser-", "pydantic-", "pydantic_core-", "annotated_types-", "typing_inspection-",
                        "pyjwt-")


def package_files(bundle: str = "etl") -> list[Path]:
    if bundle == "etl":
        files = sorted((ROOT / "etl").glob("*.py")) + [ROOT / "app" / "__init__.py", ROOT / "app" / "lambda_handler.py"]
        return [path for path in files if path.relative_to(ROOT).as_posix() not in EXCLUDED]
    if bundle == "api":
        return [ROOT / name for name in API_FILES]
    if bundle == "worker":
        return sorted((ROOT / "etl").glob("*.py")) + [ROOT / name for name in WORKER_APP_FILES]
    raise ValueError(f"unknown bundle {bundle!r}")


def _requirements_digest() -> str:
    return hashlib.sha256(WORKER_REQUIREMENTS.read_bytes() + repr(sorted(PRUNED_TOP_LEVEL)).encode()).hexdigest()[:16]


def ensure_worker_deps() -> Path:
    """Install Linux arm64 wheels once per requirements digest, then prune."""
    marker = WORKER_DEPS / ".digest"
    if marker.is_file() and marker.read_text() == _requirements_digest():
        return WORKER_DEPS
    shutil.rmtree(WORKER_DEPS, ignore_errors=True)
    WORKER_DEPS.mkdir(parents=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    "--platform", "manylinux_2_28_aarch64", "--platform", "manylinux2014_aarch64",
                    "--implementation", "cp", "--python-version", "3.13", "--only-binary=:all:",
                    "--target", str(WORKER_DEPS), "-r", str(WORKER_REQUIREMENTS)], check=True)
    for path in list(WORKER_DEPS.iterdir()):
        if path.name in PRUNED_TOP_LEVEL or path.name.lower().startswith(PRUNED_DIST_PREFIXES):
            shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink()
    for pattern in ("**/tests", "**/test", "**/__pycache__"):
        for path in list(WORKER_DEPS.glob(pattern)):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
    for path in list(WORKER_DEPS.rglob("*.pyi")):
        path.unlink()
    marker.write_text(_requirements_digest())
    return WORKER_DEPS


def _add(archive: zipfile.ZipFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = zipfile.ZipInfo(name, date_time=FIXED_DATE)
    info.external_attr = mode << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, data)


def build_zip(bundle: str = "etl") -> tuple[bytes, str]:
    buffer = io.BytesIO()
    unzipped = 0
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in package_files(bundle):
            # Normalise line endings so Windows checkouts produce the same artifact.
            data = path.read_bytes().replace(b"\r\n", b"\n")
            _add(archive, path.relative_to(ROOT).as_posix(), data)
            unzipped += len(data)
        if bundle == "worker":
            deps = ensure_worker_deps()
            for path in sorted(p for p in deps.rglob("*") if p.is_file() and p.name != ".digest"):
                data = path.read_bytes()
                executable = path.suffix == ".so" or ".so." in path.name
                _add(archive, path.relative_to(deps).as_posix(), data, 0o755 if executable else 0o644)
                unzipped += len(data)
    if unzipped > LAMBDA_UNZIPPED_LIMIT:
        raise RuntimeError(f"{bundle} bundle is {unzipped / 1048576:.1f} MiB unzipped; Lambda allows 250 MiB")
    data = buffer.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def unzipped_size(data: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return sum(info.file_size for info in archive.infolist())


def function_name(config: dict, bundle: str) -> str:
    return {"etl": config["resources"]["etl_function"], "api": config["hosting"]["api_function"],
            "worker": config["hosting"]["worker_function"]}[bundle]


def artifact_key(config: dict, digest: str, bundle: str = "etl") -> str:
    prefix = config["lake"]["artifacts_prefix"]
    return f"{prefix}/lambda/{function_name(config, bundle)}-{digest[:16]}.zip"


def upload(config: dict, data: bytes, digest: str, bundle: str = "etl") -> str:
    from etl.aws import client
    from etl.storage import S3Storage

    names = Names(config)
    key = artifact_key(config, digest, bundle)
    s3 = client("s3", names.region)
    storage = S3Storage(names.bucket, s3)
    if len(data) > MULTIPART_THRESHOLD:
        # A single 70+ MB PutObject over a slow uplink can stall and be retried from
        # zero; multipart sends 16 MB parts that are retried individually.
        from boto3.s3.transfer import TransferConfig

        written = storage.sha256_of(key) != digest
        if written:
            s3.upload_fileobj(io.BytesIO(data), names.bucket, key,
                              ExtraArgs={"ContentType": "application/zip", "Metadata": {"sha256": digest}},
                              Config=TransferConfig(multipart_threshold=MULTIPART_THRESHOLD,
                                                    multipart_chunksize=MULTIPART_THRESHOLD, max_concurrency=4))
    else:
        written = storage.put(key, data, content_type="application/zip")
    print(f"{'uploaded' if written else 'unchanged'}: s3://{names.masked(names.bucket)}/{key}")
    return key


def main() -> int:
    parser = argparse.ArgumentParser(description="Build (and upload) a Lambda package.")
    parser.add_argument("--bundle", choices=["etl", "api", "worker"], default="etl")
    parser.add_argument("--upload", action="store_true")
    args = parser.parse_args()
    setup_logging()
    config = load_config()
    data, digest = build_zip(args.bundle)
    BUILD_DIR.mkdir(exist_ok=True)
    out = BUILD_DIR / f"{function_name(config, args.bundle)}.zip"
    out.write_bytes(data)
    print(f"built {out.relative_to(ROOT)}: {len(data)} bytes zipped, {unzipped_size(data) / 1048576:.1f} MiB "
          f"unzipped, {len(package_files(args.bundle))} project files, sha256 {digest[:16]}")
    if args.upload:
        upload(config, data, digest, args.bundle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
