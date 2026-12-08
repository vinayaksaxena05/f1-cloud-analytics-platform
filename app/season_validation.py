"""Season-level data-quality validation over the curated zone (all races of one season).

Per-race contracts are already enforced by the ETL before anything is published.
These checks look *across* races, where per-race validation cannot see problems:
coverage against the season's own calendar, identifier consistency, dimension
sanity, championship arithmetic, stint/pit plausibility, telemetry coverage.

Nothing here hard-codes 2025 facts. Expectations come from the season's own
calendar and from rules that hold for every season since 2018. Results are
``pass`` / ``warn`` / ``fail`` with a concrete detail, never silently dropped.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.analytics import DATASETS
from app.apex_api.data import RaceInfo

Query = Callable[..., list[dict[str, Any]]]

# Points for P1-P10 (2010 onwards): 25+18+15+12+10+8+6+4+2+1 = 101, plus 1 for the
# fastest lap in 2019-2024. Shortened races (e.g. half points) legitimately differ.
FULL_RACE_POINTS = {101.0, 102.0}
MAX_STOPS_PER_DRIVER = 6
MAX_NULL_LAP_TIME_SHARE = 0.25


def _check(name: str, status: str, detail: str, **data: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **({"data": data} if data else {})}


def validate_season(q: Query, season: int, calendar: dict[str, RaceInfo],
                    run_items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    expected = sorted(calendar.values(), key=lambda race: race.round)
    processed = {r["race_id"] for r in q("SELECT DISTINCT race_id FROM race_results")}

    # 1. Coverage against the season's own calendar.
    missing = [race.race_id for race in expected if race.race_id not in processed]
    unknown = sorted(processed - set(calendar))
    status = "pass" if not missing and not unknown else ("fail" if unknown or not processed else "warn")
    checks.append(_check("race coverage", status,
                         f"{len(processed)}/{len(expected)} calendar races have curated results"
                         + (f"; missing {missing}" if missing else "") + (f"; not in calendar {unknown}" if unknown else ""),
                         processed=len(processed), expected=len(expected), missing=missing))

    if not processed:
        return _summary(season, checks)

    # 2. Season identifiers and race keys consistent in every dataset.
    bad_keys = []
    for dataset in DATASETS:
        rows = q(f"SELECT DISTINCT season, round, race_id FROM {dataset}")  # dataset names are fixed
        for row in rows:
            race = calendar.get(row["race_id"])
            if row["season"] != season or race is None or race.round != row["round"]:
                bad_keys.append(f"{dataset}:{row['season']}/{row['round']}/{row['race_id']}")
    checks.append(_check("season and race keys", "fail" if bad_keys else "pass",
                         f"{len(bad_keys)} inconsistent (season, round, race_id) keys" if bad_keys
                         else "every row's season, round and race_id match the calendar", examples=bad_keys[:5]))

    # 3. Duplicate keys across the whole season (per-race grain is enforced at publish time).
    grains = {"race_results": "race_id, driver", "driver_race_pace": "race_id, driver",
              "tyre_stints": "race_id, driver, stint", "pit_stops": "race_id, driver, stop_number",
              "race_conditions": "race_id", "driving_style": "race_id, driver",
              "session_results": "race_id, session, driver"}
    duplicates = {}
    for dataset, grain in grains.items():
        n = q(f"SELECT COUNT(*) AS n FROM (SELECT {grain} FROM {dataset} GROUP BY {grain} HAVING COUNT(*) > 1)")[0]["n"]
        if n:
            duplicates[dataset] = n
    checks.append(_check("duplicate keys", "fail" if duplicates else "pass",
                         f"duplicates found: {duplicates}" if duplicates else "no duplicate keys in any dataset"))

    # 4. Driver and team dimensions.
    dims = q("SELECT COUNT(DISTINCT driver) AS drivers, COUNT(DISTINCT team) AS teams, "
             "COUNT(*) FILTER (WHERE team IS NULL OR driver IS NULL) AS nulls, "
             "COUNT(*) FILTER (WHERE NOT regexp_matches(driver, '^[A-Z]{3}$')) AS bad_codes FROM race_results")[0]
    per_race = q("SELECT race_id, COUNT(*) AS n FROM race_results GROUP BY race_id "
                 "HAVING COUNT(*) < 18 OR COUNT(*) > 24")
    ok = 18 <= dims["drivers"] <= 40 and 8 <= dims["teams"] <= 14 and not dims["nulls"] and not dims["bad_codes"]
    checks.append(_check("driver and team dimensions", "pass" if ok and not per_race else "warn",
                         f"{dims['drivers']} drivers, {dims['teams']} team names, {dims['nulls']} null keys, "
                         f"{dims['bad_codes']} malformed codes; races with unusual entry counts: "
                         f"{[r['race_id'] for r in per_race] or 'none'}", **dims))

    # 5. Missing and invalid lap times.
    laps = q("SELECT race_id, COUNT(*) AS laps, COUNT(*) FILTER (WHERE lap_time_s IS NULL) AS no_time, "
             "COUNT(*) FILTER (WHERE lap_time_s <= 0 OR lap_time_s > 600) AS invalid, "
             "COUNT(*) FILTER (WHERE is_clean_lap) AS clean FROM laps GROUP BY race_id ORDER BY race_id")
    high_null = [r["race_id"] for r in laps if r["laps"] and r["no_time"] / r["laps"] > MAX_NULL_LAP_TIME_SHARE]
    invalid = sum(r["invalid"] for r in laps)
    total = sum(r["laps"] for r in laps)
    checks.append(_check("lap times", "fail" if invalid else ("warn" if high_null else "pass"),
                         f"{total} laps, {sum(r['no_time'] for r in laps)} without a time, {invalid} invalid, "
                         f"{sum(r['clean'] for r in laps)} clean; races above "
                         f"{MAX_NULL_LAP_TIME_SHARE:.0%} missing: {high_null or 'none'}",
                         laps=total, invalid=invalid, high_null_races=high_null))

    # 6. Tyre-stint integrity: each driver's stints are contiguous and cover their laps.
    gaps = q("""
        WITH s AS (
            SELECT race_id, driver, stint, start_lap, end_lap,
                   LAG(end_lap) OVER (PARTITION BY race_id, driver ORDER BY stint) AS prev_end
            FROM tyre_stints)
        SELECT race_id, driver, stint FROM s
        WHERE start_lap > end_lap OR (prev_end IS NOT NULL AND start_lap <> prev_end + 1)""")
    unknown_tyres = q("SELECT COUNT(*) AS n FROM tyre_stints WHERE compound = 'UNKNOWN'")[0]["n"]
    checks.append(_check("tyre stint integrity", "fail" if gaps else ("warn" if unknown_tyres else "pass"),
                         f"{len(gaps)} non-contiguous stints; {unknown_tyres} stints with unknown compound "
                         "(source tyre data missing, kept and flagged)", examples=gaps[:5]))

    # 7. Pit-stop plausibility.
    pits = q(f"""SELECT COUNT(*) AS stops,
                       COUNT(*) FILTER (WHERE pit_lane_time_s IS NULL) AS untimed,
                       COUNT(*) FILTER (WHERE NOT tyre_data_known) AS unknown_tyres,
                       (SELECT COUNT(*) FROM (SELECT race_id, driver FROM pit_stops GROUP BY race_id, driver
                                              HAVING COUNT(*) > {MAX_STOPS_PER_DRIVER})) AS excessive
                FROM pit_stops""")[0]
    passes = sum(int((item.get("stats") or {}).get("pit_lane_passes_without_tyre_change", 0))
                 for item in run_items or [] if str(item.get("dataset_id", "")).startswith(f"{season}/"))
    checks.append(_check("pit-stop plausibility", "warn" if pits["excessive"] else "pass",
                         f"{pits['stops']} stops ({pits['untimed']} without a plausible pit-lane time, "
                         f"{pits['unknown_tyres']} with unknown tyre data); {pits['excessive']} driver-races above "
                         f"{MAX_STOPS_PER_DRIVER} stops; {passes} pit-lane passes without a tyre change excluded",
                         **pits, pit_lane_passes_excluded=passes))

    # 8. Championship totals: Grand Prix points per race.
    totals = q("SELECT race_id, SUM(points) AS points FROM race_results GROUP BY race_id ORDER BY race_id")
    unusual = {r["race_id"]: r["points"] for r in totals if r["points"] not in FULL_RACE_POINTS}
    checks.append(_check("championship points per race", "warn" if unusual else "pass",
                         "every race awards 101-102 Grand Prix points" if not unusual else
                         f"races with non-standard totals (shortened race or data issue): {unusual}",
                         season_total=sum(r["points"] for r in totals), unusual=unusual))

    # 9. Sprint coverage (only claimed when complete).
    sprint_races = [r.race_id for r in expected if r.event_format in {"sprint", "sprint_shootout", "sprint_qualifying"}
                    and r.race_id in processed]
    with_sprint = {r["race_id"] for r in q("SELECT DISTINCT race_id FROM session_results WHERE session = 'S'")}
    if not any(r.event_format for r in expected):
        checks.append(_check("sprint results", "warn", "calendar does not record event formats; sprint points are "
                                                        "not ingested, standings use Grand Prix points only"))
    else:
        missing_sprints = sorted(set(sprint_races) - with_sprint)
        checks.append(_check("sprint results", "warn" if missing_sprints else "pass",
                             f"{len(set(sprint_races) & with_sprint)}/{len(sprint_races)} sprint events ingested"
                             + (f"; missing {missing_sprints}" if missing_sprints else ""), missing=missing_sprints))

    # 10. Telemetry availability (optional dataset).
    style = {r["race_id"] for r in q("SELECT DISTINCT race_id FROM driving_style")}
    checks.append(_check("telemetry availability", "pass" if style >= processed else "warn",
                         f"driving-style metrics for {len(style & processed)}/{len(processed)} processed races"))

    # 11. Curated schemas: every dataset exposes exactly its contract columns.
    schema_errors = []
    for dataset, columns in DATASETS.items():
        actual = tuple(r["column_name"] for r in q(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
            [dataset]))
        if actual != tuple(columns):
            schema_errors.append(dataset)
    checks.append(_check("curated schemas", "fail" if schema_errors else "pass",
                         f"schema drift in {schema_errors}" if schema_errors else "all datasets match their contracts"))
    return _summary(season, checks)


def _summary(season: int, checks: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {status: sum(1 for c in checks if c["status"] == status) for status in ("pass", "warn", "fail")}
    return {"season": season, "passed": counts["pass"], "warnings": counts["warn"], "failures": counts["fail"],
            "ok": counts["fail"] == 0, "checks": checks}
