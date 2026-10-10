"""Strict, null-aware parsers for the text values FastF1 writes to CSV.

Each parser returns ``None`` for an empty / null marker and raises ``ValueError``
for a value that is present but malformed, so validation can tell "missing" from
"corrupt".
"""

from __future__ import annotations

import re

from etl.schemas import ColumnType

NULL_MARKERS = frozenset({"", "nan", "NaN", "NaT", "None", "null", "NULL"})

# pandas timedelta text: "0 days 00:01:31.677000" (fraction optional, days may be >0)
_DURATION = re.compile(r"^(?P<days>-?\d+) days? (?P<h>\d{2}):(?P<m>\d{2}):(?P<s>\d{2})(?:\.(?P<frac>\d{1,9}))?$")
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?$")


def is_null(value: str | None) -> bool:
    return value is None or value.strip() in NULL_MARKERS


def parse_duration(value: str | None) -> float | None:
    """Return the duration in seconds."""
    if is_null(value):
        return None
    match = _DURATION.match(value.strip())
    if not match:
        raise ValueError(f"not a duration: {value!r}")
    frac = match["frac"] or "0"
    seconds = (
        int(match["days"]) * 86_400
        + int(match["h"]) * 3_600
        + int(match["m"]) * 60
        + int(match["s"])
        + int(frac) / (10 ** len(frac))
    )
    return round(seconds, 6)


def parse_int(value: str | None) -> int | None:
    if is_null(value):
        return None
    number = float(value)
    if not number.is_integer():
        raise ValueError(f"not an integer: {value!r}")
    return int(number)


def parse_float(value: str | None) -> float | None:
    if is_null(value):
        return None
    number = float(value)
    if number != number:  # NaN that slipped past NULL_MARKERS, e.g. "nan " variants
        return None
    return number


def parse_bool(value: str | None) -> bool | None:
    if is_null(value):
        return None
    text = value.strip().lower()
    if text in {"true", "1", "1.0"}:
        return True
    if text in {"false", "0", "0.0"}:
        return False
    raise ValueError(f"not a boolean: {value!r}")


def parse_string(value: str | None) -> str | None:
    if is_null(value):
        return None
    return value.strip()


def parse_timestamp(value: str | None) -> str | None:
    if is_null(value):
        return None
    if not _TIMESTAMP.match(value.strip()):
        raise ValueError(f"not a timestamp: {value!r}")
    return value.strip()


PARSERS = {
    ColumnType.STRING: parse_string,
    ColumnType.INTEGER: parse_int,
    ColumnType.FLOAT: parse_float,
    ColumnType.BOOLEAN: parse_bool,
    ColumnType.DURATION: parse_duration,
    ColumnType.TIMESTAMP: parse_timestamp,
}
