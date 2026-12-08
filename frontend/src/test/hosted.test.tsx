import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { getJson, postJson } from "../api/client";
import { resolve } from "../api/hosted";
import type { Job, SeasonsPayload } from "../api/types";
import { SeasonProvider } from "../lib/season";
import { JobDetail, Seasons } from "../pages/Seasons";
import { fixtureMeta } from "./fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  sessionStorage.clear();
  localStorage.clear();
});

describe("hosted path resolution", () => {
  it.each([
    ["/season/2024/summary", "/data/v1/2024/summary.json"],
    ["/season/2023/progression?top=5", "/data/v1/2023/progression.json"],
    ["/races?season=2024", "/data/v1/2024/races.json"],
    ["/races", "/data/v1/2025/races.json"],
    ["/races/sao_paulo/pit-stops?season=2024", "/data/v1/2024/races/sao_paulo/pit-stops.json"],
    ["/races/monaco/laps?driver=LEC&limit=200&season=2024", "/data/v1/2024/races/monaco/laps/LEC.json"],
    ["/telemetry/monaco/drivers?season=2024", "/data/v1/2024/telemetry/monaco/drivers.json"],
    ["/telemetry/monaco/LEC/laps/36?max_points=900&season=2025", "/data/v1/2025/telemetry/monaco/LEC/36.json"],
    ["/datasets?season=2024", "/data/v1/2024/datasets.json"],
    ["/datasets/pit_stops/preview?race_id=monaco&limit=25&offset=0&season=2024", "/data/v1/2024/datasets/pit_stops/monaco.json"],
    ["/seasons", "/api/seasons"],
    ["/jobs/2024-20261012120000-abcdef", "/api/jobs/2024-20261012120000-abcdef"],
    ["/pipeline/status?limit=6", "/api/pipeline/status?limit=6"],
    ["/health", "/api/health"],
  ])("%s -> %s", (path, url) => {
    expect(resolve(path, 2025).url).toBe(url);
  });

  it("never builds a file path from unvalidated input", () => {
    expect(resolve("/races/../../secret/laps?driver=VER", 2025).url.startsWith("/api/")).toBe(true);
    expect(resolve("/telemetry/monaco/lec/laps/1", 2025).url.startsWith("/api/")).toBe(true);
    expect(resolve("/races/monaco/laps?driver=../x", 2025).url).toBe("/data/v1/2025/datasets/laps/monaco.json");
  });

  it("pages and filters a bounded preview file client-side", () => {
    const { transform } = resolve("/datasets/pit_stops/preview?race_id=monaco&driver=LEC&limit=1&offset=1&season=2024", 2025);
    const body = { meta: fixtureMeta(), data: { columns: [], rows: [{ driver: "LEC", n: 1 }, { driver: "VER", n: 2 }, { driver: "LEC", n: 3 }] } };
    const out = transform!(body) as { data: { rows: { n: number }[] }; meta: { total: number } };
    expect(out.data.rows.map((r) => r.n)).toEqual([3]);
    expect(out.meta.total).toBe(2);
  });
});

describe("hosted client", () => {
  it("reports unpublished data clearly instead of a raw S3 error", async () => {
    vi.stubEnv("VITE_APEX_HOSTED", "1");
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<Error/>", { status: 404 })));
    await expect(getJson("/season/2023/summary")).rejects.toMatchObject({ code: "not_published", status: 404 });
  });

  it("sends the operator token and the body hash required by CloudFront OAC", async () => {
    vi.stubEnv("VITE_APEX_HOSTED", "1");
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ data: {}, meta: {} }), { status: 202 }));
    vi.stubGlobal("fetch", fetchMock);
    await postJson("/jobs", { season: 2024 }, "tok");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const headers = init.headers as Record<string, string>;
    expect(url).toBe("/api/jobs");
    expect(headers["X-Apex-Operator-Token"]).toBe("tok");
    // sha256('{"season":2024}')
    expect(headers["x-amz-content-sha256"]).toMatch(/^[0-9a-f]{64}$/);
  });
});

const seasonsPayload: SeasonsPayload = {
  seasons: [
    { season: 2025, status: "AVAILABLE", data_status: "AVAILABLE", protected: true, published: true, races_available: 24,
      races_expected: 24, active_job_id: null, last_job_id: null, last_job_status: null, last_requested_at: null,
      last_started_at: null, last_completed_at: "2026-10-12T10:00:00Z", validation_summary: { passed: 9, warnings: 2, failures: 0 },
      error_summary: [], retry_count: 0, pipeline_version: "2.0.0" },
    { season: 2024, status: "NOT_PROCESSED", data_status: "NOT_PROCESSED", protected: false, published: false,
      races_available: null, races_expected: null, active_job_id: null, last_job_id: null, last_job_status: null,
      last_requested_at: null, last_started_at: null, last_completed_at: null, validation_summary: null, error_summary: [],
      retry_count: 0, pipeline_version: null },
  ],
  policy: { min_season: 2018, max_season: 2025, protected: [2025], max_jobs_per_day: 3, max_job_runtime_s: 5400,
    worker_concurrency: 2, jobs_enabled: true,
    estimate: { races_per_season: "20-24", seconds_per_race: 90, basis: "measured" } },
  active_job: null,
};

function mockRoutes(routes: Record<string, unknown>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const key = Object.keys(routes).find((k) => url.startsWith(k));
    if (!key) return new Response("{}", { status: 404 });
    const value = routes[key];
    const body = typeof value === "function" ? (value as (i?: RequestInit) => unknown)(init) : value;
    return new Response(JSON.stringify(body), { status: init?.method === "POST" ? 202 : 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("Seasons page", () => {
  it("shows status per season, protects 2025 and confirms the workload before submitting", async () => {
    vi.stubEnv("VITE_APEX_HOSTED", "1");
    const job = { job_id: "2024-20261012120000-abcdef", season: 2024, status: "QUEUED", races_expected: null,
      races_succeeded: 0, races_failed: 0, race_states: {}, races: [], errors: [], requested_at: "2026-10-12T12:00:00Z" };
    const fetchMock = mockRoutes({
      "/api/seasons": { data: seasonsPayload, meta: fixtureMeta({ source: "aws-dynamodb" }) },
      "/api/jobs?": { data: [], meta: fixtureMeta({ source: "aws-dynamodb" }) },
      "/api/jobs/": { data: job, meta: fixtureMeta({ source: "aws-dynamodb" }) },
      "/api/jobs": () => ({ data: job, meta: fixtureMeta({ source: "aws-dynamodb" }) }),
      "/data/v1/2025/races.json": { data: [], meta: fixtureMeta() },
      "/data/v1/2025/pace.json": { data: [], meta: fixtureMeta() },
      "/data/v1/2025/tyres.json": { data: { compounds: [] }, meta: fixtureMeta() },
      "/data/": { data: {}, meta: fixtureMeta() },
    });
    render(<MemoryRouter><SeasonProvider><Seasons /></SeasonProvider></MemoryRouter>);

    const card2025 = await screen.findByTestId("season-2025");
    expect(within(card2025).getByText("AVAILABLE")).toBeInTheDocument();
    expect(within(card2025).queryByRole("button", { name: /Process|Reprocess/ })).toBeNull();
    const card2024 = screen.getByTestId("season-2024");
    expect(within(card2024).getByText("NOT PROCESSED")).toBeInTheDocument();

    fireEvent.click(within(card2024).getByRole("button", { name: "Process Season" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Process the 2024 season?");
    expect(dialog).toHaveTextContent(/always-free allowance/);
    expect(dialog).toHaveTextContent(/No out-of-pocket charge/);
    const submit = within(dialog).getByRole("button", { name: "Process 2024" });
    expect(submit).toBeDisabled(); // no token yet
    fireEvent.change(within(dialog).getByLabelText("Operator token"), { target: { value: "secret-token" } });
    fireEvent.click(submit);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const post = fetchMock.mock.calls.find(([, init]) => (init as RequestInit | undefined)?.method === "POST")!;
    expect(JSON.parse((post[1] as RequestInit).body as string)).toEqual({ season: 2024, include_telemetry: true });
    expect(await screen.findByText(/race list not known yet/)).toBeInTheDocument();
  });
});

const baseJob: Job = {
  job_id: "2024-20261012120000-abcdef", season: 2024, status: "RUNNING", requested_at: "2026-10-12T12:00:00Z",
  started_at: "2026-10-12T12:00:05Z", completed_at: null, heartbeat_at: "2026-10-12T12:03:00Z", pipeline_version: "2.0.0",
  reprocess: false, include_telemetry: true, retry_of: null, races_expected: 24, races_succeeded: 3, races_failed: 1,
  race_states: { SUCCEEDED: 3, FAILED: 1, PENDING: 20 }, errors: [], dataset_locations: null, published: false,
  finalizing: false, validation: null,
  races: [{ race_id: "bahrain", round: 1, name: "Bahrain Grand Prix", status: "SUCCEEDED", sessions: ["Q"], duration_s: 61 },
    { race_id: "saudi_arabian", round: 2, name: "Saudi Arabian Grand Prix", status: "FAILED", error: "source down" }],
};

describe("job progress", () => {
  it("shows reported counts, not an invented percentage", () => {
    render(<JobDetail job={baseJob} />);
    expect(screen.getByTestId("races-progress")).toHaveTextContent("4 / 24");
    const bar = screen.getByRole("progressbar", { name: "Races processed" });
    expect(bar).toHaveAttribute("aria-valuenow", "4");
    expect(screen.queryByText(/%/)).toBeNull();
    expect(screen.getByText("source down")).toBeInTheDocument();
  });

  it("shows no progress bar before the worker has planned the race list", () => {
    render(<JobDetail job={{ ...baseJob, status: "QUEUED", races_expected: null, races_succeeded: 0, races_failed: 0, races: [], race_states: {} }} />);
    expect(screen.getByTestId("races-progress")).toHaveTextContent("race list not known yet");
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("offers a safe retry with the failure reason for failed jobs", () => {
    const retry = vi.fn();
    render(<JobDetail job={{ ...baseJob, status: "PARTIAL", errors: ["saudi_arabian: source down"] }} onRetry={retry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("saudi_arabian: source down");
    fireEvent.click(screen.getByRole("button", { name: "Retry failed races" }));
    expect(retry).toHaveBeenCalled();
    expect(screen.getByText(/Completed races are skipped/)).toBeInTheDocument();
  });
});
