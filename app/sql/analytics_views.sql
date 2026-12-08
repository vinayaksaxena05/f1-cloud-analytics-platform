-- Analytical views over the curated datasets.
-- Base views (race_results, driver_race_pace, tyre_stints, pit_stops,
-- race_conditions, driving_style) are created by app/analytics.py with explicit
-- column types. Points are Grand Prix points only: the source data contains race
-- sessions, not sprint sessions.

-- Championship progression: cumulative points and standing after every round.
CREATE OR REPLACE VIEW vw_championship_progression AS
WITH driver_rounds AS (
    SELECT
        rr.season,
        rr.round,
        rr.race_id,
        rr.driver,
        rr.team,
        rr.points,
        SUM(rr.points) OVER (
            PARTITION BY rr.season, rr.driver
            ORDER BY rr.round
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) AS cumulative_points
    FROM race_results AS rr
)
SELECT
    dr.season,
    dr.round,
    dr.race_id,
    dr.driver,
    dr.team,
    dr.points,
    dr.cumulative_points,
    RANK() OVER (PARTITION BY dr.season, dr.round ORDER BY dr.cumulative_points DESC) AS standing
FROM driver_rounds AS dr;

-- Final driver standings with wins/podiums.
CREATE OR REPLACE VIEW vw_driver_standings AS
SELECT
    rr.season,
    rr.driver,
    ANY_VALUE(rr.full_name) AS full_name,
    -- Team of the driver's most recent race (drivers can switch teams mid-season).
    ARG_MAX(rr.team, rr.round) AS latest_team,
    SUM(rr.points) AS points,
    COUNT(*) FILTER (WHERE rr.finish_position = 1) AS wins,
    COUNT(*) FILTER (WHERE rr.finish_position <= 3) AS podiums,
    COUNT(*) AS races,
    RANK() OVER (PARTITION BY rr.season ORDER BY SUM(rr.points) DESC) AS standing
FROM race_results AS rr
GROUP BY rr.season, rr.driver;

-- Constructor (team) standings.
CREATE OR REPLACE VIEW vw_team_standings AS
SELECT
    rr.season,
    rr.team,
    SUM(rr.points) AS points,
    COUNT(*) FILTER (WHERE rr.finish_position = 1) AS wins,
    ROUND(AVG(rr.finish_position), 2) AS avg_finish_position,
    RANK() OVER (PARTITION BY rr.season ORDER BY SUM(rr.points) DESC) AS standing
FROM race_results AS rr
GROUP BY rr.season, rr.team;

-- Season pace & consistency per driver (lower relative_pace = faster;
-- lower consistency_cv = more consistent). Requires >= 3 races with pace data.
CREATE OR REPLACE VIEW vw_driver_season_pace AS
SELECT
    p.season,
    p.driver,
    ARG_MAX(p.team, p.round) AS latest_team,
    COUNT(*) AS races_with_pace,
    SUM(p.clean_laps) AS clean_laps,
    ROUND(AVG(p.relative_pace), 5) AS avg_relative_pace,
    ROUND(MEDIAN(p.gap_to_best_median_s), 3) AS median_gap_to_best_s,
    ROUND(AVG(p.consistency_cv), 5) AS avg_consistency_cv
FROM driver_race_pace AS p
GROUP BY p.season, p.driver
HAVING COUNT(*) >= 3;

-- Tyre degradation by compound (dry compounds, stints with a fitted slope).
-- Slope includes fuel burn-off, so it is typically negative; compare compounds
-- relative to each other rather than reading absolute values as wear.
CREATE OR REPLACE VIEW vw_tyre_degradation_by_compound AS
SELECT
    ts.season,
    ts.compound,
    COUNT(*) AS stints,
    ROUND(AVG(ts.laps), 1) AS avg_stint_laps,
    ROUND(MEDIAN(ts.degradation_s_per_lap), 4) AS median_degradation_s_per_lap,
    ROUND(QUANTILE_CONT(ts.degradation_s_per_lap, 0.25), 4) AS p25_degradation_s_per_lap,
    ROUND(QUANTILE_CONT(ts.degradation_s_per_lap, 0.75), 4) AS p75_degradation_s_per_lap
FROM tyre_stints AS ts
WHERE ts.degradation_s_per_lap IS NOT NULL
  AND ts.compound IN ('SOFT', 'MEDIUM', 'HARD')
GROUP BY ts.season, ts.compound;

-- Pit-lane time by team (only stops with a plausible timed duration).
CREATE OR REPLACE VIEW vw_team_pit_lane_times AS
SELECT
    ps.season,
    rr.team,
    COUNT(*) AS timed_stops,
    ROUND(MEDIAN(ps.pit_lane_time_s), 2) AS median_pit_lane_time_s,
    ROUND(MIN(ps.pit_lane_time_s), 2) AS fastest_pit_lane_time_s
FROM pit_stops AS ps
INNER JOIN race_results AS rr
    ON rr.season = ps.season AND rr.race_id = ps.race_id AND rr.driver = ps.driver
WHERE ps.pit_lane_time_s IS NOT NULL
GROUP BY ps.season, rr.team;

-- Strategy summary: stops per driver per race.
CREATE OR REPLACE VIEW vw_race_strategy AS
SELECT
    rr.season,
    rr.round,
    rr.race_id,
    rr.driver,
    rr.team,
    rr.finish_position,
    COUNT(ps.stop_number) AS pit_stops,
    STRING_AGG(ps.compound_after, ' > ' ORDER BY ps.stop_number) AS compounds_after_stops
FROM race_results AS rr
LEFT JOIN pit_stops AS ps
    ON ps.season = rr.season AND ps.race_id = rr.race_id AND ps.driver = rr.driver
GROUP BY rr.season, rr.round, rr.race_id, rr.driver, rr.team, rr.finish_position;

-- Standings including sprint points. Only meaningful when every sprint event of
-- the season has session_results rows (session = 'S'); the API checks coverage
-- before exposing these and otherwise reports Grand Prix points only.
CREATE OR REPLACE VIEW vw_driver_standings_with_sprints AS
WITH gp AS (
    SELECT rr.season, rr.driver, ARG_MAX(rr.team, rr.round) AS latest_team, SUM(rr.points) AS gp_points
    FROM race_results AS rr
    GROUP BY rr.season, rr.driver
),
sprint AS (
    SELECT sr.season, sr.driver, SUM(COALESCE(sr.points, 0)) AS sprint_points
    FROM session_results AS sr
    WHERE sr.session = 'S'
    GROUP BY sr.season, sr.driver
)
SELECT
    gp.season,
    gp.driver,
    gp.latest_team,
    gp.gp_points,
    COALESCE(sprint.sprint_points, 0) AS sprint_points,
    gp.gp_points + COALESCE(sprint.sprint_points, 0) AS points,
    RANK() OVER (PARTITION BY gp.season ORDER BY gp.gp_points + COALESCE(sprint.sprint_points, 0) DESC) AS standing
FROM gp
LEFT JOIN sprint
    ON sprint.season = gp.season AND sprint.driver = gp.driver;

CREATE OR REPLACE VIEW vw_team_standings_with_sprints AS
WITH points AS (
    SELECT rr.season, rr.team, rr.points AS gp_points, 0.0 AS sprint_points FROM race_results AS rr
    UNION ALL
    SELECT sr.season, sr.team, 0.0 AS gp_points, COALESCE(sr.points, 0) AS sprint_points
    FROM session_results AS sr
    WHERE sr.session = 'S'
)
SELECT
    p.season,
    p.team,
    SUM(p.gp_points) AS gp_points,
    SUM(p.sprint_points) AS sprint_points,
    SUM(p.gp_points + p.sprint_points) AS points,
    RANK() OVER (PARTITION BY p.season ORDER BY SUM(p.gp_points + p.sprint_points) DESC) AS standing
FROM points AS p
GROUP BY p.season, p.team;
