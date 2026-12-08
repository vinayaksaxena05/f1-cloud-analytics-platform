/**
 * Hosted mode (AWS: CloudFront + S3 + Lambda). Analytics reads are served from
 * static JSON published per season under /data/v1/<season>/ (app/publish.py);
 * only seasons, jobs and pipeline status go to the /api Lambda.
 *
 * resolve() maps every read path the pages use to its published file. Query
 * parameters that select a subset (driver, pagination) are applied client-side to
 * the bounded file, so the browser only ever downloads one race / one driver.
 */

export function isHosted(): boolean {
  return import.meta.env.VITE_APEX_HOSTED === "1";
}

export interface Resolved {
  url: string;
  /** Applied to the parsed JSON body (client-side filtering/paging of a bounded file). */
  transform?: (body: unknown) => unknown;
}

type Env = { data: unknown; meta: Record<string, unknown> };

const SEASON_FILES: Record<string, string> = {
  summary: "summary.json", standings: "standings.json", progression: "progression.json", pace: "pace.json",
  tyres: "tyres.json", "driving-style": "driving-style.json",
};
const RACE_KINDS = new Set(["results", "pace", "stints", "pit-stops", "weather", "driving-style"]);
const SLUG = /^[a-z0-9_]{2,40}$/;
const DRIVER = /^[A-Z]{3}$/;
const DATASET = /^[a-z_]{2,40}$/;

function page(body: unknown, limit: number, offset: number, filter?: (row: Record<string, unknown>) => boolean): Env {
  const env = body as Env;
  const holder = env.data as { rows?: Record<string, unknown>[] } | Record<string, unknown>[];
  const rows = Array.isArray(holder) ? holder : holder.rows ?? [];
  const kept = filter ? rows.filter(filter) : rows;
  const slice = kept.slice(offset, offset + limit);
  const data = Array.isArray(holder) ? slice : { ...holder, rows: slice };
  return { data, meta: { ...env.meta, total: kept.length, limit, offset } };
}

function int(params: URLSearchParams, name: string, fallback: number): number {
  const value = Number(params.get(name) ?? fallback);
  return Number.isFinite(value) && value >= 0 ? Math.floor(value) : fallback;
}

/** Map an API path (as the pages request it) to the hosted URL, or to /api for dynamic routes. */
export function resolve(path: string, defaultSeason: number): Resolved {
  const [pathname, query = ""] = path.split("?");
  const params = new URLSearchParams(query);
  const season = Number(params.get("season") ?? defaultSeason);
  const base = `/data/v1/${season}`;
  const parts = pathname.split("/").filter(Boolean);

  if (parts[0] === "season" && parts.length === 3 && SEASON_FILES[parts[2]]) {
    return { url: `/data/v1/${Number(parts[1])}/${SEASON_FILES[parts[2]]}` };
  }
  if (parts[0] === "races" && parts.length === 1) return { url: `${base}/races.json` };
  if (parts[0] === "races" && parts.length === 3 && SLUG.test(parts[1])) {
    if (RACE_KINDS.has(parts[2])) return { url: `${base}/races/${parts[1]}/${parts[2]}.json` };
    if (parts[2] === "laps") {
      const driver = params.get("driver") ?? "";
      const limit = int(params, "limit", 200);
      const offset = int(params, "offset", 0);
      if (DRIVER.test(driver)) {
        return { url: `${base}/races/${parts[1]}/laps/${driver}.json`, transform: (b) => page(b, limit, offset) };
      }
      return {
        url: `${base}/datasets/laps/${parts[1]}.json`,
        transform: (b) => {
          const paged = page(b, limit, offset);
          return { data: (paged.data as { rows: unknown[] }).rows, meta: paged.meta };
        },
      };
    }
  }
  if (parts[0] === "telemetry" && SLUG.test(parts[1] ?? "")) {
    if (parts.length === 3 && parts[2] === "drivers") return { url: `${base}/telemetry/${parts[1]}/drivers.json` };
    if (parts.length === 5 && DRIVER.test(parts[2]) && parts[3] === "laps" && /^\d{1,3}$/.test(parts[4])) {
      return { url: `${base}/telemetry/${parts[1]}/${parts[2]}/${Number(parts[4])}.json` };
    }
  }
  if (parts[0] === "datasets" && parts.length === 1) {
    const search = (params.get("search") ?? "").toLowerCase();
    return {
      url: `${base}/datasets.json`,
      transform: search ? (b) => {
        const env = b as Env;
        const rows = (env.data as { name: string; description: string }[])
          .filter((d) => `${d.name} ${d.description}`.toLowerCase().includes(search));
        return { data: rows, meta: { ...env.meta, total: rows.length } };
      } : undefined,
    };
  }
  if (parts[0] === "datasets" && parts.length === 3 && parts[2] === "preview" && DATASET.test(parts[1])) {
    const race = params.get("race_id") ?? "";
    const driver = params.get("driver");
    const limit = int(params, "limit", 50);
    const offset = int(params, "offset", 0);
    if (!SLUG.test(race)) return { url: `${base}/datasets/${parts[1]}/_requires_race.json` };
    return {
      url: `${base}/datasets/${parts[1]}/${race}.json`,
      transform: (b) => page(b, limit, offset, driver ? (row) => row.driver === driver : undefined),
    };
  }
  // Dynamic routes (health, seasons, jobs, pipeline/*) are served by the hosted Lambda API.
  return { url: `/api${path}` };
}

/** SHA-256 hex of a request body: CloudFront OAC requires it for POSTs to a Lambda function URL. */
export async function sha256Hex(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
