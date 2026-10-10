"""Minimal stateless read-only HTTP API over the curated zone (stdlib only).

This is the application tier that the production reference architecture
(docs/load-balancing-and-scaling.md) would run on EC2 instances behind an ALB.
It is stateless: every instance builds the same in-memory DuckDB views from the
curated data at start-up, so any instance can serve any request and instances
can be replaced freely.

    python app/api.py --port 8080 --lake data_cache
    GET /health  GET /api/driver-standings  GET /api/team-standings
    GET /api/pace  GET /api/tyres  GET /api/pit-lane  GET / (dashboard, if built)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.analytics import connect  # noqa: E402

logger = logging.getLogger("f1cap.api")

ENDPOINTS = {
    "/api/driver-standings": "SELECT standing, driver, full_name, latest_team, points, wins, podiums "
                             "FROM vw_driver_standings ORDER BY standing, driver",
    "/api/team-standings": "SELECT standing, team, points, wins FROM vw_team_standings ORDER BY standing",
    "/api/pace": "SELECT driver, latest_team, races_with_pace, avg_relative_pace, avg_consistency_cv "
                 "FROM vw_driver_season_pace ORDER BY avg_relative_pace",
    "/api/tyres": "SELECT compound, stints, avg_stint_laps, median_degradation_s_per_lap "
                  "FROM vw_tyre_degradation_by_compound ORDER BY compound",
    "/api/pit-lane": "SELECT team, timed_stops, median_pit_lane_time_s FROM vw_team_pit_lane_times "
                     "ORDER BY median_pit_lane_time_s",
}


def make_handler(con, instance_id: str, dashboard: Path):
    rows_loaded = con.execute("SELECT COUNT(*) FROM race_results").fetchone()[0]
    started = time.time()

    class Handler(BaseHTTPRequestHandler):
        server_version = "f1cap-api/1"

        def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Instance-Id", instance_id)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            path = self.path.split("?", 1)[0]
            if path == "/health":
                healthy = rows_loaded > 0
                body = {"status": "ok" if healthy else "no-data", "instance": instance_id,
                        "race_result_rows": rows_loaded, "uptime_s": round(time.time() - started, 1)}
                self._send(200 if healthy else 503, json.dumps(body).encode())
            elif path in ENDPOINTS:
                cursor = con.cursor()  # per-request cursor: DuckDB connections are not shared across threads
                result = cursor.execute(ENDPOINTS[path])
                names = [d[0] for d in result.description]
                rows = [dict(zip(names, row)) for row in result.fetchall()]
                self._send(200, json.dumps({"instance": instance_id, "rows": rows}, default=str).encode())
            elif path == "/" and dashboard.is_file():
                self._send(200, dashboard.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, b'{"error": "not found"}')

        def log_message(self, fmt: str, *args) -> None:
            logger.debug("%s %s", instance_id, fmt % args)

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--lake", type=Path, default=ROOT / "data_cache")
    parser.add_argument("--season", type=int, default=2025)
    parser.add_argument("--instance-id", default=os.environ.get("INSTANCE_ID", f"local-{os.getpid()}"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    con = connect(args.lake, args.season)
    server = ThreadingHTTPServer((args.host, args.port),
                                make_handler(con, args.instance_id, ROOT / "dist" / "dashboard.html"))
    logger.info("serving %s on http://%s:%d", args.instance_id, args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
