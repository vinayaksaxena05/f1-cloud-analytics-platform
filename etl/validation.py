"""Validation at the two pipeline boundaries: raw input and curated output.

Raw validation turns CSV bytes into typed rows and a report. A file that fails
validation is *rejected*: it is never transformed, and the reasons are recorded in
the run status and logs (never silently dropped).
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any

from etl.parsing import PARSERS, is_null
from etl.schemas import (
    CURATED_GRAIN,
    CURATED_NOT_NULL,
    CURATED_SCHEMAS,
    RawFileContract,
)

# Cap how many example errors are kept so a badly broken file can't bloat logs.
MAX_ERROR_EXAMPLES = 5


class DataValidationError(Exception):
    """Input or output data violates its contract. Not retryable."""

    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []


@dataclass
class ValidationReport:
    file_name: str
    row_count: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    null_counts: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "file": self.file_name,
            "rows": self.row_count,
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
        }


def decode_csv(content: bytes) -> list[dict[str, str]]:
    text = content.decode("utf-8-sig")  # tolerate a BOM from Excel-edited files
    return list(csv.DictReader(io.StringIO(text)))


def validate_raw_file(
    contract: RawFileContract,
    content: bytes,
    max_bytes: int,
) -> tuple[ValidationReport, list[dict[str, Any]]]:
    """Validate a raw CSV against its contract and return (report, typed_rows).

    typed_rows contains only the contract columns, parsed to Python types. When
    the report is not ok, typed_rows must not be used.
    """
    report = ValidationReport(file_name=contract.name)

    if len(content) == 0:
        report.errors.append("file is empty")
        return report, []
    if len(content) > max_bytes:
        report.errors.append(f"file size {len(content)} bytes exceeds limit {max_bytes}")
        return report, []

    try:
        raw_rows = decode_csv(content)
    except (UnicodeDecodeError, csv.Error) as exc:
        report.errors.append(f"unreadable CSV: {exc}")
        return report, []

    header = set(raw_rows[0].keys()) if raw_rows else set(_header_only(content))
    missing = [name for name in contract.required_columns if name not in header]
    if missing:
        report.errors.append(f"missing required columns: {missing}")
        return report, []

    report.row_count = len(raw_rows)
    if not contract.min_rows <= report.row_count <= contract.max_rows:
        report.errors.append(
            f"row count {report.row_count} outside expected range "
            f"[{contract.min_rows}, {contract.max_rows}]"
        )
        return report, []

    typed_rows: list[dict[str, Any]] = [{} for _ in raw_rows]
    for spec in contract.columns:
        parser = PARSERS[spec.type]
        nulls = 0
        bad_examples: list[str] = []
        bad_count = 0
        for index, raw_row in enumerate(raw_rows):
            value = raw_row.get(spec.name)
            if is_null(value):
                nulls += 1
                typed_rows[index][spec.name] = None
                continue
            try:
                typed_rows[index][spec.name] = parser(value)
            except ValueError:
                bad_count += 1
                typed_rows[index][spec.name] = None
                if len(bad_examples) < MAX_ERROR_EXAMPLES:
                    bad_examples.append(f"row {index + 2}: {value!r}")
        report.null_counts[spec.name] = nulls
        if bad_count:
            report.errors.append(
                f"column {spec.name!r}: {bad_count} value(s) not parseable as {spec.type.value}; "
                f"examples {bad_examples}"
            )
        null_ratio = nulls / report.row_count
        if null_ratio > spec.max_null_ratio:
            report.errors.append(
                f"column {spec.name!r}: null ratio {null_ratio:.1%} exceeds {spec.max_null_ratio:.0%}"
            )
        elif nulls and spec.max_null_ratio < 1.0:
            # Only columns with a null budget are worth reporting; columns such as
            # PitInTime are null on most laps by design.
            report.warnings.append(f"column {spec.name!r}: {nulls} null value(s) ({null_ratio:.1%})")

    return report, typed_rows


def _header_only(content: bytes) -> list[str]:
    first_line = content.decode("utf-8-sig").splitlines()[0] if content else ""
    return next(csv.reader([first_line]), [])


def check_unique(rows: list[dict[str, Any]], key: tuple[str, ...], label: str) -> list[str]:
    """Return error strings for duplicate keys (empty list when unique)."""
    seen: set[tuple] = set()
    duplicates: list[tuple] = []
    for row in rows:
        value = tuple(row.get(column) for column in key)
        if value in seen and len(duplicates) < MAX_ERROR_EXAMPLES:
            duplicates.append(value)
        seen.add(value)
    if duplicates:
        return [f"{label}: duplicate key {key} values, e.g. {duplicates}"]
    return []


def validate_curated(dataset: str, rows: list[dict[str, Any]]) -> list[str]:
    """Validate a curated dataset before it is published. Returns error strings."""
    errors: list[str] = []
    expected = CURATED_SCHEMAS[dataset]
    for row in rows[:1]:
        if tuple(row.keys()) != expected:
            errors.append(f"{dataset}: columns {tuple(row.keys())} != schema {expected}")
    for column in CURATED_NOT_NULL[dataset]:
        null_rows = sum(1 for row in rows if row.get(column) is None)
        if null_rows:
            errors.append(f"{dataset}: {null_rows} null value(s) in non-nullable column {column!r}")
    errors.extend(check_unique(rows, CURATED_GRAIN[dataset], dataset))
    return errors
