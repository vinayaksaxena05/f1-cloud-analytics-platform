import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { ApiError, getJson, useApi } from "../api/client";
import { ErrorState, Provenance } from "../components/ui";
import { SeasonProvider } from "../lib/season";
import { Overview } from "../pages/Overview";
import { fixtureMeta, progressionFixture, standingsFixture, summaryFixture } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown; delay?: number }>;

function mockFetch(routes: Routes) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input).replace(/^\/api/, "");
    const match = Object.keys(routes).find((key) => url.startsWith(key));
    if (!match) return new Response(JSON.stringify({ code: "not_mocked", message: url }), { status: 404 });
    const { status = 200, body, delay = 0 } = routes[match];
    if (delay) await new Promise((r) => setTimeout(r, delay));
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe("getJson", () => {
  it("maps API error bodies to ApiError with the server's code", async () => {
    mockFetch({ "/x": { status: 403, body: { error: "request_failed", code: "aws_access_denied", message: "denied" } } });
    await expect(getJson("/x")).rejects.toMatchObject({ status: 403, code: "aws_access_denied", message: "denied" });
  });

  it("reports an unreachable API instead of a generic failure", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(getJson("/x")).rejects.toMatchObject({ code: "api_unreachable" });
  });
});

describe("useApi", () => {
  it("never returns the previous path's data for a new path", async () => {
    mockFetch({
      "/laps?driver=AAA": { body: { driver: "AAA" } },
      "/laps?driver=BBB": { body: { driver: "BBB" }, delay: 30 },
    });
    const { result, rerender } = renderHook(({ path }) => useApi<{ driver: string }>(path),
      { initialProps: { path: "/laps?driver=AAA" } });
    await waitFor(() => expect(result.current.data?.driver).toBe("AAA"));
    rerender({ path: "/laps?driver=BBB" });
    expect(result.current.data).toBeNull(); // stale AAA data must not leak into BBB's view
    await waitFor(() => expect(result.current.data?.driver).toBe("BBB"));
  });

  it("does nothing for a null path", async () => {
    const fetchMock = mockFetch({});
    const { result } = renderHook(() => useApi(null));
    await act(async () => {});
    expect(fetchMock).not.toHaveBeenCalled();
    expect(result.current.loading).toBe(false);
  });
});

describe("provenance", () => {
  it("labels demo data as not production", () => {
    render(<Provenance meta={fixtureMeta({ source: "local-demo", verified: false, mode: "demo" })} />);
    expect(screen.getByText(/DEMO · not production/)).toBeInTheDocument();
  });
  it("labels stale cloud data", () => {
    render(<Provenance meta={fixtureMeta({ stale: true, warning: "refresh failed" })} />);
    expect(screen.getByText(/stale/)).toBeInTheDocument();
  });
  it("labels verified AWS data", () => {
    render(<Provenance meta={fixtureMeta()} />);
    expect(screen.getByText(/AWS S3/)).toBeInTheDocument();
  });
});

describe("error state", () => {
  it("shows the message, a remediation hint and the code", () => {
    render(<ErrorState error={new ApiError(503, "aws_credentials_unavailable", "No credentials")} />);
    expect(screen.getByRole("alert")).toHaveTextContent("No credentials");
    expect(screen.getByRole("alert")).toHaveTextContent(/aws configure/);
    expect(screen.getByRole("alert")).toHaveTextContent("aws_credentials_unavailable · HTTP 503");
  });
});

describe("Overview page", () => {
  it("renders season tiles and standings from the API", async () => {
    mockFetch({
      "/season/2025/summary": { body: summaryFixture },
      "/season/2025/standings": { body: standingsFixture },
      "/season/2025/progression": { body: progressionFixture },
      "/races": { body: { meta: fixtureMeta(), data: [] } },
      "/pipeline/status": { body: { meta: fixtureMeta({ source: "aws-dynamodb" }),
        data: { summary: { counts: { SUCCEEDED: 24 }, datasets: 24, latest_update: null, duration_ms: null, with_warnings: 0 }, runs: [] } } },
      "/pipeline/operations": { status: 503, body: { code: "aws_unreachable", message: "offline" } },
      "/seasons": { status: 404, body: { code: "not_found", message: "local API without seasons" } },
    });
    render(<MemoryRouter><SeasonProvider><Overview /></SeasonProvider></MemoryRouter>);
    expect(await screen.findByText("24/24")).toBeInTheDocument();
    expect(screen.getByText("Lando Norris · 394 pts")).toBeInTheDocument();
    // VER appears in the progression legend and the standings table.
    expect((await screen.findAllByText("VER")).length).toBeGreaterThanOrEqual(2);
    // A failing operations call is shown as such, not hidden or faked.
    expect(await screen.findByText("aws_unreachable")).toBeInTheDocument();
  });
});
