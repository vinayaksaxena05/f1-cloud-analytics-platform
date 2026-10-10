"""Generate a self-contained static HTML dashboard from the curated zone.

No server, no BI licence: one HTML file (Plotly bundled inline, works offline)
built from the DuckDB analytical views. Every chart has a table view, hover
tooltips, light/dark themes from validated palette steps, and selective direct
labels (see docs/architecture.md, "Dashboard").

    python scripts/sync_curated.py              # mirror curated/ from S3 -> data_cache/
    python app/dashboard.py --lake data_cache   # -> dist/dashboard.html
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plotly.offline import get_plotlyjs  # noqa: E402

from app.analytics import connect, query  # noqa: E402

# Validated with the dataviz palette validator (adjacent pairlist, both modes).
THEMES = {
    "light": {
        "surface": "#fcfcfb", "page": "#f9f9f7", "ink": "#0b0b0b", "ink2": "#52514e",
        "muted": "#898781", "grid": "#e1e0d9", "axis": "#c3c2b7", "border": "rgba(11,11,11,0.10)",
        "s1": "#2a78d6", "s2": "#eb6834", "s3": "#1baf7a", "s4": "#eda100", "s5": "#e87ba4",
    },
    "dark": {
        "surface": "#1a1a19", "page": "#0d0d0d", "ink": "#f0efec", "ink2": "#c3c2b7",
        "muted": "#898781", "grid": "#2c2c2a", "axis": "#383835", "border": "rgba(255,255,255,0.10)",
        "s1": "#3987e5", "s2": "#d95926", "s3": "#199e70", "s4": "#c98500", "s5": "#d55181",
    },
}
SERIES = ["{s1}", "{s2}", "{s3}", "{s4}", "{s5}"]
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


def base_layout(x_title: str, y_title: str, **extra) -> dict:
    axis = {"gridcolor": "{grid}", "linecolor": "{axis}", "zeroline": False, "showline": True,
            "tickfont": {"color": "{muted}", "size": 11}, "title": {"font": {"color": "{ink2}", "size": 12}}}
    layout = {
        "paper_bgcolor": "{surface}", "plot_bgcolor": "{surface}",
        "font": {"family": FONT, "color": "{ink}", "size": 12},
        "margin": {"l": 64, "r": 24, "t": 12, "b": 52},
        "xaxis": {**axis, "title": {**axis["title"], "text": x_title}},
        "yaxis": {**axis, "title": {**axis["title"], "text": y_title}},
        "hoverlabel": {"bgcolor": "{surface}", "bordercolor": "{axis}", "font": {"color": "{ink}", "family": FONT}},
        "legend": {"orientation": "h", "y": 1.08, "x": 0, "font": {"color": "{ink2}"}},
        "showlegend": False,
        "barcornerradius": 4,
    }
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(layout.get(key), dict):
            layout[key] = {**layout[key], **value}
        else:
            layout[key] = value
    return layout


def endpoint_labels(ends: list[dict], axis_max: float, plot_px: float = 260, min_gap_px: float = 14) -> list[dict]:
    """Right-edge labels nudged apart so close finishers (NOR/VER/PIA) never overlap."""
    px_per_unit = plot_px / (axis_max * 1.05)
    placed: list[float] = []
    labels = []
    for end in sorted(ends, key=lambda e: -e["cumulative_points"]):
        natural = end["cumulative_points"] * px_per_unit
        position = natural if not placed else min(natural, placed[-1] - min_gap_px)
        placed.append(position)
        labels.append({"x": end["round"], "y": end["cumulative_points"], "text": f"{end['driver']} {end['cumulative_points']:.0f}",
                       "xanchor": "left", "xshift": 6, "yshift": position - natural, "showarrow": False,
                       "font": {"color": "{ink}", "size": 11}})
    return labels


def label_positions(points: list[tuple[float, float]], labelled: list[bool], x_tol: float, y_tol: float) -> list[str]:
    """Put a label below its point when another labelled point sits just above it."""
    positions, taken = [], []
    for (x, y), show in zip(points, labelled):
        clash = show and any(abs(x - tx) < x_tol and abs(y - ty) < y_tol for tx, ty in taken)
        positions.append("bottom center" if clash else "top center")
        if show:
            taken.append((x, y))
    return positions


def table_html(rows: list[dict], columns: list[tuple[str, str]]) -> str:
    head = "".join(f"<th>{html.escape(label)}</th>" for _, label in columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(_fmt(row[key]))}</td>" for key, _ in columns) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.4g}" if abs(value) < 1 else f"{value:,.2f}".rstrip("0").rstrip(".")
    return str(value)


def championship(con) -> dict:
    top = [r["driver"] for r in query(con, "SELECT driver FROM vw_driver_standings ORDER BY standing, driver LIMIT 5")]
    rows = query(con, """
        SELECT p.driver, p.round, p.race_id, p.cumulative_points, p.standing
        FROM vw_championship_progression AS p
        WHERE p.driver IN (SELECT UNNEST($1::VARCHAR[]))
        ORDER BY p.driver, p.round""", [top])
    traces, ends = [], []
    for index, driver in enumerate(top):
        series = [r for r in rows if r["driver"] == driver]
        traces.append({
            "type": "scatter", "mode": "lines", "name": driver,
            "x": [r["round"] for r in series], "y": [r["cumulative_points"] for r in series],
            "customdata": [[r["race_id"].replace("_", " ").title(), r["standing"]] for r in series],
            "line": {"color": SERIES[index], "width": 2},
            "hovertemplate": f"<b>{driver}</b> · R%{{x}} %{{customdata[0]}}<br>%{{y:.0f}} pts (P%{{customdata[1]}})<extra></extra>",
        })
        ends.append(series[-1])
    annotations = endpoint_labels(ends, axis_max=max(r["cumulative_points"] for r in ends))
    standings = query(con, "SELECT standing, driver, latest_team, points, wins, podiums FROM vw_driver_standings ORDER BY standing, driver")
    return {
        "id": "championship", "title": "Championship progression - top 5",
        "subtitle": "Cumulative Grand Prix points after each round (sprint points are not in the source data).",
        "figure": {"data": traces, "layout": base_layout("Round", "Cumulative points", showlegend=True, annotations=annotations,
                                                          hovermode="x unified", margin={"r": 70})},
        "table": table_html(standings, [("standing", "Pos"), ("driver", "Driver"), ("latest_team", "Team"),
                                        ("points", "Points"), ("wins", "Wins"), ("podiums", "Podiums")]),
    }


def team_standings(con) -> dict:
    rows = query(con, "SELECT team, points, wins, avg_finish_position, standing FROM vw_team_standings ORDER BY points")
    leader = rows[-1]
    return {
        "id": "teams", "title": "Constructors' standings",
        "subtitle": f"{leader['team']} lead with {leader['points']:.0f} Grand Prix points.",
        "figure": {"data": [{
            "type": "bar", "orientation": "h", "x": [r["points"] for r in rows], "y": [r["team"] for r in rows],
            "marker": {"color": "{s1}"}, "customdata": [[r["wins"], r["avg_finish_position"]] for r in rows],
            "hovertemplate": "<b>%{y}</b><br>%{x:.0f} pts · %{customdata[0]} wins · avg finish %{customdata[1]}<extra></extra>",
        }], "layout": base_layout("Points", "", bargap=0.35, margin={"l": 130})},
        "table": table_html(list(reversed(rows)), [("standing", "Pos"), ("team", "Team"), ("points", "Points"),
                                                   ("wins", "Wins"), ("avg_finish_position", "Avg finish")]),
    }


def pace_consistency(con) -> dict:
    rows = query(con, """
        SELECT driver, latest_team, races_with_pace, avg_relative_pace, avg_consistency_cv, median_gap_to_best_s
        FROM vw_driver_season_pace WHERE races_with_pace >= 10 ORDER BY avg_relative_pace""")
    fastest = {r["driver"] for r in rows[:5]}
    steadiest = {r["driver"] for r in sorted(rows, key=lambda r: r["avg_consistency_cv"])[:3]}
    labelled = fastest | steadiest
    xs = [round(r["avg_consistency_cv"] * 100, 3) for r in rows]
    ys = [round((r["avg_relative_pace"] - 1) * 100, 3) for r in rows]
    positions = label_positions(list(zip(xs, ys)), [r["driver"] in labelled for r in rows], x_tol=0.04, y_tol=0.15)
    return {
        "id": "pace", "title": "Race pace vs consistency (2025 season)",
        "subtitle": "Down = faster than the race median; left = more consistent lap times. Drivers with >= 10 races of clean-lap data.",
        "figure": {"data": [{
            "type": "scatter", "mode": "markers+text",
            "x": xs, "y": ys,
            "text": [r["driver"] if r["driver"] in labelled else "" for r in rows],
            "textposition": positions, "textfont": {"color": "{ink2}", "size": 11},
            "customdata": [[r["driver"], r["latest_team"], r["races_with_pace"], r["median_gap_to_best_s"]] for r in rows],
            "marker": {"color": "{s1}", "size": 10, "line": {"color": "{surface}", "width": 2}},
            "hovertemplate": "<b>%{customdata[0]}</b> · %{customdata[1]}<br>%{y:+.2f}% vs race median · "
                             "lap-time CV %{x:.2f}%<br>median gap to best %{customdata[3]:.2f}s · %{customdata[2]} races<extra></extra>",
        }], "layout": base_layout("Lap-time variation, CV % (lower = more consistent)",
                                  "Pace vs race median, % (lower = faster)")},
        "table": table_html(rows, [("driver", "Driver"), ("latest_team", "Team"), ("races_with_pace", "Races"),
                                   ("avg_relative_pace", "Relative pace"), ("avg_consistency_cv", "Consistency CV"),
                                   ("median_gap_to_best_s", "Median gap (s)")]),
    }


def tyres(con) -> dict:
    order = ["SOFT", "MEDIUM", "HARD"]
    rows = {r["compound"]: r for r in query(con, "SELECT * FROM vw_tyre_degradation_by_compound")}
    data = [rows[c] for c in order if c in rows]
    return {
        "id": "tyres", "title": "Tyre degradation by compound",
        "subtitle": "Median lap-time change per lap of tyre age within a stint; whiskers = interquartile range. "
                    "Includes fuel burn-off, so compare compounds relative to each other.",
        "figure": {"data": [{
            "type": "bar", "x": [r["compound"].title() for r in data], "y": [r["median_degradation_s_per_lap"] for r in data],
            "marker": {"color": "{s1}"},
            "error_y": {"type": "data", "symmetric": False, "color": "{muted}", "thickness": 1.5, "width": 6,
                        "array": [r["p75_degradation_s_per_lap"] - r["median_degradation_s_per_lap"] for r in data],
                        "arrayminus": [r["median_degradation_s_per_lap"] - r["p25_degradation_s_per_lap"] for r in data]},
            "customdata": [[r["stints"], r["avg_stint_laps"]] for r in data],
            "hovertemplate": "<b>%{x}</b><br>median %{y:+.3f} s/lap<br>%{customdata[0]} stints · avg %{customdata[1]} laps<extra></extra>",
        }], "layout": base_layout("Compound", "Seconds per lap of tyre age", bargap=0.55,
                                  yaxis={"zeroline": True, "zerolinecolor": "{axis}"})},
        "table": table_html(data, [("compound", "Compound"), ("stints", "Stints"), ("avg_stint_laps", "Avg stint laps"),
                                   ("median_degradation_s_per_lap", "Median s/lap"),
                                   ("p25_degradation_s_per_lap", "P25"), ("p75_degradation_s_per_lap", "P75")]),
    }


def pit_lane(con) -> dict:
    rows = query(con, "SELECT team, timed_stops, median_pit_lane_time_s, fastest_pit_lane_time_s "
                      "FROM vw_team_pit_lane_times ORDER BY median_pit_lane_time_s DESC")
    return {
        "id": "pits", "title": "Pit-lane time by team",
        "subtitle": "Median pit entry-to-exit time across all timed stops (dot plot: the axis does not start at zero).",
        "figure": {"data": [{
            "type": "scatter", "mode": "markers", "x": [r["median_pit_lane_time_s"] for r in rows],
            "y": [r["team"] for r in rows], "marker": {"color": "{s1}", "size": 11, "line": {"color": "{surface}", "width": 2}},
            "customdata": [[r["timed_stops"], r["fastest_pit_lane_time_s"]] for r in rows],
            "hovertemplate": "<b>%{y}</b><br>median %{x:.2f}s · fastest %{customdata[1]:.2f}s · %{customdata[0]} stops<extra></extra>",
        }], "layout": base_layout("Median pit-lane time (s)", "", margin={"l": 130})},
        "table": table_html(list(reversed(rows)), [("team", "Team"), ("timed_stops", "Timed stops"),
                                                   ("median_pit_lane_time_s", "Median (s)"),
                                                   ("fastest_pit_lane_time_s", "Fastest (s)")]),
    }


def driving_style(con) -> dict | None:
    rows = query(con, """
        SELECT driver, COUNT(*) AS races, ROUND(AVG(full_throttle_ratio) * 100, 2) AS full_throttle_pct,
               ROUND(AVG(braking_ratio) * 100, 2) AS braking_pct, ROUND(AVG(coasting_ratio) * 100, 2) AS coasting_pct,
               ROUND(AVG(gear_changes_per_km), 2) AS gear_changes_per_km, MAX(max_speed_kph) AS top_speed_kph
        FROM driving_style GROUP BY driver HAVING COUNT(*) >= 10 ORDER BY driver""")
    if not rows:
        return None
    by_throttle = sorted(rows, key=lambda r: r["full_throttle_pct"])
    by_brake = sorted(rows, key=lambda r: r["braking_pct"])
    labelled = {r["driver"] for r in by_throttle[:2] + by_throttle[-2:] + by_brake[:2] + by_brake[-2:]}
    return {
        "id": "style", "title": "Driving style from telemetry",
        "subtitle": "Share of moving telemetry samples at full throttle (>= 98%) vs on the brakes, averaged over races. "
                    "Raw telemetry (5.7 GB) is processed locally; only these aggregates are stored in the cloud.",
        "figure": {"data": [{
            "type": "scatter", "mode": "markers+text", "x": [r["braking_pct"] for r in rows],
            "y": [r["full_throttle_pct"] for r in rows],
            "text": [r["driver"] if r["driver"] in labelled else "" for r in rows], "textposition": "top center",
            "textfont": {"color": "{ink2}", "size": 11},
            "marker": {"color": "{s1}", "size": 10, "line": {"color": "{surface}", "width": 2}},
            "customdata": [[r["driver"], r["races"], r["coasting_pct"], r["gear_changes_per_km"]] for r in rows],
            "hovertemplate": "<b>%{customdata[0]}</b> · %{customdata[1]} races<br>full throttle %{y:.1f}% · braking %{x:.1f}%"
                             "<br>coasting %{customdata[2]:.1f}% · %{customdata[3]:.2f} gear changes/km<extra></extra>",
        }], "layout": base_layout("Braking, % of samples", "Full throttle, % of samples")},
        "table": table_html(rows, [("driver", "Driver"), ("races", "Races"), ("full_throttle_pct", "Full throttle %"),
                                   ("braking_pct", "Braking %"), ("coasting_pct", "Coasting %"),
                                   ("gear_changes_per_km", "Gear changes/km"), ("top_speed_kph", "Top speed")]),
    }


def stat_tiles(con) -> list[tuple[str, str, str]]:
    leader = query(con, "SELECT driver, full_name, points FROM vw_driver_standings ORDER BY standing LIMIT 1")[0]
    laps = query(con, "SELECT SUM(laps_total) AS laps, SUM(clean_laps) AS clean FROM driver_race_pace")[0]
    races = query(con, "SELECT COUNT(DISTINCT race_id) AS n FROM race_results")[0]["n"]
    stops = query(con, "SELECT COUNT(*) AS n FROM pit_stops")[0]["n"]
    return [
        ("Grand Prix points leader", f"{leader['driver']}", f"{leader['full_name']} · {leader['points']:.0f} pts"),
        ("Races processed", f"{races}", "2025 season, all rounds"),
        ("Clean laps analysed", f"{laps['clean']:,}", f"of {laps['laps']:,} laps by drivers with pace data"),
        ("Pit stops detected", f"{stops:,}", "tyre changes; pit-lane passes excluded"),
    ]


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>F1 Cloud Analytics - 2025 season</title>
<style>
:root {{ color-scheme: light; {light_vars} }}
@media (prefers-color-scheme: dark) {{ :root:where(:not([data-theme="light"])) {{ color-scheme: dark; {dark_vars} }} }}
:root[data-theme="dark"] {{ color-scheme: dark; {dark_vars} }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--page); color: var(--ink); font-family: {font}; }}
main {{ max-width: 1180px; margin: 0 auto; padding: 28px 20px 48px; }}
header {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }}
h1 {{ font-size: 22px; margin: 0 0 4px; font-weight: 650; }}
.meta {{ color: var(--ink2); font-size: 13px; margin: 0; }}
button {{ font: inherit; font-size: 13px; color: var(--ink); background: var(--surface); border: 1px solid var(--border);
         border-radius: 8px; padding: 6px 12px; cursor: pointer; }}
.tiles {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin: 20px 0; }}
.tile {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }}
.tile .label {{ color: var(--ink2); font-size: 12px; }}
.tile .value {{ font-size: 30px; font-weight: 650; margin: 4px 0 2px; }}
.tile .sub {{ color: var(--muted); font-size: 12px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(520px, 1fr)); gap: 16px; }}
.card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 16px 16px 10px; }}
.card.wide {{ grid-column: 1 / -1; }}
.card h2 {{ font-size: 15px; margin: 0 0 2px; font-weight: 600; }}
.card p {{ color: var(--ink2); font-size: 12.5px; margin: 0 0 8px; line-height: 1.4; }}
.chart {{ width: 100%; height: 360px; }}
details {{ margin-top: 6px; font-size: 12.5px; }}
summary {{ color: var(--ink2); cursor: pointer; padding: 4px 0; }}
table {{ border-collapse: collapse; width: 100%; margin-top: 6px; font-variant-numeric: tabular-nums; }}
th, td {{ text-align: left; padding: 4px 8px; border-bottom: 1px solid var(--grid); }}
th {{ color: var(--ink2); font-weight: 600; }}
footer {{ color: var(--muted); font-size: 12px; margin-top: 24px; line-height: 1.5; }}
</style></head>
<body><main>
<header><div><h1>F1 Cloud Analytics Platform - 2025 season</h1>
<p class="meta">{source} · generated {generated}</p></div>
<button id="theme" type="button" aria-label="Toggle colour theme">Theme: system</button></header>
<section class="tiles">{tiles}</section>
<section class="grid">{cards}</section>
<footer>Data: FastF1-derived race files (laps, results, weather) processed by the AWS Lambda ETL into the S3 curated zone,
queried locally with DuckDB. Points are Grand Prix points only. Every chart has a table view; hover any mark for details.</footer>
</main>
<script>{plotly}</script>
<script>
const THEMES = {themes};
const FIGS = {figs};
function activeTheme() {{
  const forced = document.documentElement.dataset.theme;
  if (forced) return forced;
  return matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}}
function resolve(value, t) {{
  if (typeof value === 'string') return value.replace(/\\{{(\\w+)\\}}/g, (_, k) => (k in t ? t[k] : _));
  if (Array.isArray(value)) return value.map(v => resolve(v, t));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, resolve(v, t)]));
  return value;
}}
function render() {{
  const t = THEMES[activeTheme()];
  for (const fig of FIGS) {{
    Plotly.react(fig.id, resolve(fig.figure.data, t), resolve(fig.figure.layout, t),
                 {{displaylogo: false, responsive: true, modeBarButtonsToRemove: ['lasso2d', 'select2d']}});
  }}
}}
const requested = new URLSearchParams(location.search).get('theme');
if (requested === 'light' || requested === 'dark') document.documentElement.dataset.theme = requested;
const modes = [undefined, 'light', 'dark'];
document.getElementById('theme').addEventListener('click', (e) => {{
  const current = modes.indexOf(document.documentElement.dataset.theme);
  const next = modes[(current + 1) % modes.length];
  if (next) document.documentElement.dataset.theme = next; else delete document.documentElement.dataset.theme;
  e.target.textContent = 'Theme: ' + (next || 'system');
  render();
}});
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', render);
render();
</script></body></html>
"""


def css_vars(theme: dict) -> str:
    return " ".join(f"--{key}: {value};" for key, value in theme.items())


def build(lake: Path, season: int, out: Path, source_label: str) -> Path:
    con = connect(lake, season)
    sections = [championship(con), team_standings(con), pace_consistency(con), tyres(con), pit_lane(con)]
    style = driving_style(con)
    if style:
        sections.append(style)
    cards = "".join(
        f'<article class="card{" wide" if s["id"] == "championship" else ""}"><h2>{html.escape(s["title"])}</h2>'
        f'<p>{html.escape(s["subtitle"])}</p><div class="chart" id="{s["id"]}" role="img" '
        f'aria-label="{html.escape(s["title"])}"></div>'
        f'<details><summary>Table view</summary>{s["table"]}</details></article>'
        for s in sections
    )
    tiles = "".join(
        f'<div class="tile"><div class="label">{html.escape(label)}</div><div class="value">{html.escape(value)}</div>'
        f'<div class="sub">{html.escape(sub)}</div></div>' for label, value, sub in stat_tiles(con)
    )
    page = PAGE.format(
        light_vars=css_vars(THEMES["light"]), dark_vars=css_vars(THEMES["dark"]), font=FONT,
        source=html.escape(source_label), generated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        tiles=tiles, cards=cards, plotly=get_plotlyjs(), themes=json.dumps(THEMES),
        figs=json.dumps([{"id": s["id"], "figure": s["figure"]} for s in sections]),
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lake", type=Path, default=ROOT / "data_cache",
                        help="Directory containing curated/<season>/ (data_cache = S3 mirror, local_lake = local run)")
    parser.add_argument("--season", type=int, default=2025)
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "dashboard.html")
    args = parser.parse_args()
    label = "Source: S3 curated zone (synced mirror)" if args.lake.name == "data_cache" else f"Source: {args.lake}"
    out = build(args.lake, args.season, args.out, label)
    print(f"wrote {out} ({out.stat().st_size / 1024 / 1024:.1f} MiB, self-contained)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
