"""Analytics queries behind every APEX read endpoint, independent of the web framework.

The local FastAPI app (``main.py``) and the static publisher (``app/publish.py``)
both call these methods, so the hosted site serves exactly the numbers the local
API computes. Nothing here imports FastAPI; errors are ``ApiError``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.apex_api.data import RaceInfo
from app.apex_api.errors import ApiError

Query = Callable[..., list[dict[str, Any]]]

DATASET_DOCS = {
    "race_results": ("Official classification per driver: grid, finish, status, points.", "Lambda ETL"),
    "driver_race_pace": ("Clean-lap pace and consistency per driver per race.", "Lambda ETL"),
    "tyre_stints": ("Tyre sets per driver: compound, laps, average clean lap, degradation slope.", "Lambda ETL"),
    "pit_stops": ("Pit stops (tyre changes) with pit-lane time; pit-lane passes excluded.", "Lambda ETL"),
    "race_conditions": ("Weather summary per race.", "Lambda ETL"),
    "driving_style": ("Telemetry-derived driving-style ratios per driver per race.", "telemetry job (DuckDB)"),
    "session_results": ("Sprint (S) and qualifying (Q) classifications per driver.", "season worker"),
    "laps": ("Every lap, typed, with clean-lap classification and exclusion reason.", "Lambda ETL"),
}

RACE_QUERIES = {
    "results": ("SELECT * EXCLUDE (season) FROM race_results WHERE race_id = ? "
                "ORDER BY finish_position NULLS LAST, driver"),
    "pace": "SELECT * EXCLUDE (season) FROM driver_race_pace WHERE race_id = ? ORDER BY median_lap_s",
    "stints": "SELECT * EXCLUDE (season) FROM tyre_stints WHERE race_id = ? ORDER BY driver, stint",
    "pit-stops": "SELECT * EXCLUDE (season) FROM pit_stops WHERE race_id = ? ORDER BY in_lap, driver",
    "weather": "SELECT * EXCLUDE (season) FROM race_conditions WHERE race_id = ?",
    "driving-style": "SELECT * EXCLUDE (season) FROM driving_style WHERE race_id = ? ORDER BY driver",
}

LAP_COLUMNS = ("driver, team, lap_number, lap_time_s, sector1_s, sector2_s, sector3_s, tyre_stint, compound, "
               "tyre_life, position, is_clean_lap, exclusion_reason")

GP_ONLY = "Grand Prix points only (sprint results not ingested)"


class AnalyticsService:
    def __init__(self, query: Query, calendar: dict[str, RaceInfo], season: int, lake_root: Path):
        self.q = query
        self.calendar = calendar
        self.season = season
        self.lake_root = Path(lake_root)

    def race(self, race_id: str) -> RaceInfo:
        race = self.calendar.get(race_id)
        if race is None:
            raise ApiError(404, "race_not_found", f"Unknown race '{race_id}' for {self.season}. See /api/races.")
        return race

    # ------------------------------------------------------------------ season
    def summary(self) -> dict[str, Any]:
        counts = self.q("SELECT COUNT(DISTINCT race_id) AS races, COUNT(DISTINCT driver) AS drivers, "
                        "COUNT(DISTINCT team) AS teams FROM race_results")[0]
        laps = self.q("SELECT COUNT(*) AS laps, COUNT(*) FILTER (WHERE is_clean_lap) AS clean FROM laps")[0]
        stops = self.q("SELECT COUNT(*) AS n FROM pit_stops")[0]["n"]
        leader = self.q("SELECT driver, full_name, latest_team AS team, points, wins FROM vw_driver_standings "
                        "ORDER BY standing, driver LIMIT 1")
        team = self.q("SELECT team, points, wins FROM vw_team_standings ORDER BY standing, team LIMIT 1")
        latest = self.q("SELECT race_id, round, driver AS winner, team FROM race_results WHERE finish_position = 1 "
                        "ORDER BY round DESC LIMIT 1")
        markers = sorted((self.lake_root / "processed" / str(self.season)).glob("*/_SUCCESS.json"))
        last = max((json.loads(p.read_text(encoding="utf-8")).get("completed_at", "") for p in markers), default=None)
        if latest:
            latest[0]["name"] = self.race(latest[0]["race_id"]).name
        return {"season": self.season, "races_in_calendar": len(self.calendar), "races_processed": counts["races"],
                "drivers": counts["drivers"], "teams": counts["teams"], "laps": laps["laps"],
                "clean_laps": laps["clean"], "pit_stops": stops, "leader": leader[0] if leader else None,
                "constructor_leader": team[0] if team else None, "latest_race": latest[0] if latest else None,
                "last_processed_at": last or None}

    def sprint_coverage(self) -> dict[str, Any]:
        """Whether sprint points can be claimed: every sprint event must have ingested results."""
        sprint_races = sorted(r.race_id for r in self.calendar.values() if r.event_format in
                              {"sprint", "sprint_shootout", "sprint_qualifying"})
        ingested = {row["race_id"] for row in self.q(
            "SELECT DISTINCT race_id FROM session_results WHERE session = 'S'")}
        processed = {row["race_id"] for row in self.q("SELECT DISTINCT race_id FROM race_results")}
        expected = [race for race in sprint_races if race in processed]
        missing = sorted(set(expected) - ingested)
        return {"sprint_events": len(expected), "sprint_results_ingested": len(set(expected) & ingested),
                "missing": missing, "complete": bool(expected) and not missing,
                "format_known": any(r.event_format for r in self.calendar.values())}

    def standings(self) -> dict[str, Any]:
        drivers = self.q("SELECT standing, driver, full_name, latest_team AS team, points, wins, podiums, races "
                         "FROM vw_driver_standings ORDER BY standing, driver")
        teams = self.q("SELECT standing, team, points, wins, avg_finish_position FROM vw_team_standings "
                       "ORDER BY standing, team")
        coverage = self.sprint_coverage()
        result: dict[str, Any] = {"drivers": drivers, "teams": teams, "points_basis": GP_ONLY,
                                  "sprint_coverage": coverage}
        if coverage["complete"]:
            result["drivers_with_sprints"] = self.q(
                "SELECT standing, driver, latest_team AS team, gp_points, sprint_points, points "
                "FROM vw_driver_standings_with_sprints ORDER BY standing, driver")
            result["teams_with_sprints"] = self.q(
                "SELECT standing, team, gp_points, sprint_points, points FROM vw_team_standings_with_sprints "
                "ORDER BY standing, team")
            result["points_basis_with_sprints"] = "Grand Prix + sprint points (all sprint results ingested)"
        elif coverage["sprint_events"]:
            result["points_basis"] = (f"Grand Prix points only: sprint results ingested for "
                                      f"{coverage['sprint_results_ingested']}/{coverage['sprint_events']} sprints")
        return result

    def progression(self, top: int) -> list[dict[str, Any]]:
        return self.q("""
            SELECT p.driver, p.round, p.race_id, p.points, p.cumulative_points, p.standing
            FROM vw_championship_progression AS p
            WHERE p.driver IN (SELECT driver FROM vw_driver_standings ORDER BY standing, driver LIMIT ?)
            ORDER BY p.round, p.driver""", [top])

    def season_pace(self, min_races: int) -> list[dict[str, Any]]:
        return self.q("SELECT driver, latest_team AS team, races_with_pace, clean_laps, avg_relative_pace, "
                      "median_gap_to_best_s, avg_consistency_cv FROM vw_driver_season_pace "
                      "WHERE races_with_pace >= ? ORDER BY avg_relative_pace", [min_races])

    def tyres(self) -> dict[str, Any]:
        return {
            "compounds": self.q("SELECT * FROM vw_tyre_degradation_by_compound ORDER BY compound"),
            "pit_lane": self.q("SELECT team, timed_stops, median_pit_lane_time_s, fastest_pit_lane_time_s "
                               "FROM vw_team_pit_lane_times ORDER BY median_pit_lane_time_s"),
            "stops": self.q("SELECT COUNT(*) AS pit_stops, COUNT(DISTINCT race_id) AS races, "
                            "ROUND(COUNT(*) / NULLIF(COUNT(DISTINCT race_id || driver), 0), 2) AS stops_per_driver_race "
                            "FROM pit_stops")[0],
            "note": "Degradation slope includes fuel burn-off; compare compounds relative to each other.",
        }

    def driving_style(self) -> list[dict[str, Any]]:
        return self.q("""SELECT driver, COUNT(*) AS races, AVG(full_throttle_ratio) AS full_throttle_ratio,
                                AVG(braking_ratio) AS braking_ratio, AVG(coasting_ratio) AS coasting_ratio,
                                AVG(drs_open_ratio) AS drs_open_ratio, AVG(gear_changes_per_km) AS gear_changes_per_km,
                                MAX(max_speed_kph) AS top_speed_kph
                         FROM driving_style GROUP BY driver ORDER BY driver""")

    # ------------------------------------------------------------------ races
    def races(self) -> list[dict[str, Any]]:
        winners = {r["race_id"]: r for r in self.q(
            "SELECT race_id, driver, team, laps_completed FROM race_results WHERE finish_position = 1")}
        poles = {r["race_id"]: r["driver"] for r in self.q(
            "SELECT race_id, driver FROM race_results WHERE grid_position = 1")}
        rain = {r["race_id"]: r["rainfall_observed"] for r in self.q(
            "SELECT race_id, rainfall_observed FROM race_conditions")}
        items = []
        for race in sorted(self.calendar.values(), key=lambda r: r.round):
            winner = winners.get(race.race_id)
            items.append({**{k: v for k, v in race.__dict__.items() if k != "source_folder"},
                          "processed": race.race_id in winners or race.race_id in rain,
                          "winner": winner["driver"] if winner else None,
                          "winner_team": winner["team"] if winner else None,
                          "pole": poles.get(race.race_id), "rainfall": rain.get(race.race_id),
                          "laps": winner["laps_completed"] if winner else None})
        return items

    def race_dataset(self, race_id: str, kind: str) -> list[dict[str, Any]]:
        race = self.race(race_id)
        rows = self.q(RACE_QUERIES[kind], [race.race_id])
        if not rows:
            raise ApiError(404, "race_not_processed", f"No {kind} data for {race.race_id} in the curated zone.")
        return rows

    def race_laps(self, race_id: str, driver: str | None) -> list[dict[str, Any]]:
        race = self.race(race_id)
        sql = f"SELECT {LAP_COLUMNS} FROM laps WHERE race_id = ?"
        params: list[Any] = [race.race_id]
        if driver:
            sql += " AND driver = ?"
            params.append(driver)
        rows = self.q(sql + " ORDER BY driver, lap_number", params)
        if not rows:
            raise ApiError(404, "laps_not_found", f"No laps for {race.race_id}{' / ' + driver if driver else ''}.")
        return rows

    def lap_drivers(self, race_id: str) -> list[str]:
        return [r["driver"] for r in self.q("SELECT DISTINCT driver FROM laps WHERE race_id = ? ORDER BY driver",
                                            [self.race(race_id).race_id])]

    def teams(self, race_id: str) -> dict[str, str]:
        return {r["driver"]: r["team"] for r in self.q("SELECT driver, team FROM race_results WHERE race_id = ?",
                                                        [race_id])}

    # ------------------------------------------------------------------ datasets
    def dataset_catalog(self, files: Callable[[str], list[tuple[str, dict[str, Any]]]], columns: Callable,
                        grain: dict[str, list[str]], run_note: str, search: str | None = None) -> list[dict[str, Any]]:
        result = []
        for name, (description, producer) in DATASET_DOCS.items():
            if search and search.lower() not in f"{name} {description}".lower():
                continue
            found = files(name)
            rows = self.q(f"SELECT COUNT(*) AS n FROM {name}")[0]["n"] if found else 0  # name is allow-listed
            partitions = sorted({k.split("race_id=")[-1].split("/")[0] if "race_id=" in k else k.split("/")[2]
                                 for k, _ in found})
            if name == "driving_style":
                validation = "schema + grain + plausibility validated before publish by the telemetry job"
            elif name == "session_results":
                validation = "schema + grain + points/time plausibility validated before publish by the season worker"
            else:
                validation = f"schema + grain validated before publish; {run_note}"
            result.append({
                "name": name, "zone": "processed" if name == "laps" else "curated",
                "description": description, "grain": grain[name], "columns": columns(name),
                "partitions": partitions, "objects": len(found), "bytes": sum(v["size"] for _, v in found),
                "rows": rows, "last_modified": max((v["last_modified"] for _, v in found), default=None),
                "produced_by": producer, "validation": validation,
            })
        return result

    def dataset_preview(self, name: str, grain: list[str], race_id: str | None, driver: str | None,
                        limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
        if name not in DATASET_DOCS:
            raise ApiError(404, "dataset_not_found", f"Unknown dataset '{name}'.")
        where, params = [], []
        if race_id:
            where.append("race_id = ?")
            params.append(race_id)
        if driver:
            where.append("driver = ?")
            params.append(driver)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        total = self.q(f"SELECT COUNT(*) AS n FROM {name}{clause}", params)[0]["n"]  # name is allow-listed above
        rows = self.q(f"SELECT * FROM {name}{clause} ORDER BY {', '.join(grain)} LIMIT ? OFFSET ?",
                      [*params, limit, offset])
        return rows, total
