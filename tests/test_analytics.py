from __future__ import annotations

from app.analytics import connect, query
from etl import lake
from etl.pipeline import process_race
from etl.status import LocalStatusStore


def build_curated(sample_lake, tmp_path):
    status = LocalStatusStore(tmp_path / "status.json")
    for race_id in ("australian", "monaco", "abu_dhabi"):
        assert process_race(sample_lake, status, lake.manifest_key(2025, race_id)).status == "SUCCEEDED"
    return connect(sample_lake.root, 2025)


def test_championship_progression_is_cumulative(sample_lake, tmp_path):
    con = build_curated(sample_lake, tmp_path)
    rows = query(con, """
        SELECT round, points, cumulative_points FROM vw_championship_progression
        WHERE driver = 'NOR' ORDER BY round""")
    assert [r["round"] for r in rows] == [1, 8, 24]
    running = 0.0
    for row in rows:
        running += row["points"]
        assert row["cumulative_points"] == running
    # 2025 Australian GP: Norris won.
    assert rows[0]["points"] == 25.0


def test_standings_have_one_row_per_driver_and_team(sample_lake, tmp_path):
    con = build_curated(sample_lake, tmp_path)
    drivers = query(con, "SELECT driver, COUNT(*) n FROM vw_driver_standings GROUP BY driver HAVING n > 1")
    assert drivers == []
    total_driver = query(con, "SELECT SUM(points) p FROM vw_driver_standings")[0]["p"]
    total_team = query(con, "SELECT SUM(points) p FROM vw_team_standings")[0]["p"]
    assert total_driver == total_team > 0


def test_views_compile_when_optional_dataset_missing(tmp_path):
    con = connect(tmp_path / "empty_lake", 2025)
    assert query(con, "SELECT COUNT(*) n FROM vw_driver_season_pace")[0]["n"] == 0
    assert query(con, "SELECT COUNT(*) n FROM driving_style")[0]["n"] == 0


def test_typed_columns(sample_lake, tmp_path):
    con = build_curated(sample_lake, tmp_path)
    types = dict(con.execute("SELECT column_name, column_type FROM (DESCRIBE pit_stops)").fetchall())
    assert types["pit_lane_time_s"] == "DOUBLE" and types["tyre_data_known"] == "BOOLEAN"
