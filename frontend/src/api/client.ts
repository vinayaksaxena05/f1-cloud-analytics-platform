import { useCallback, useEffect, useState } from "react";
import { isHosted, resolve, sha256Hex } from "./hosted";
import type { Envelope } from "./types";

export const API_BASE = "/api";
export const DEFAULT_SEASON = 2025;

/** An error returned by the APEX API ({error, code, message}) or a network failure. */
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly details?: Record<string, unknown>,
  ) {
    super(message);
  }
}

const unreachable = () => isHosted()
  ? "APEX could not reach AWS. Check your connection and reload."
  : "The local APEX API is not reachable. Is scripts/run-apex.ps1 running?";

async function parse<T>(response: Response, url: string, transform?: (body: unknown) => unknown): Promise<T> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // fall through: non-JSON body is reported below
  }
  if (!response.ok) {
    if (isHosted() && url.startsWith("/data/") && (response.status === 404 || response.status === 403)) {
      throw new ApiError(404, "not_published",
        "Not published for this season: it has not been processed yet, or the source has no such data.");
    }
    const b = (body ?? {}) as { code?: string; message?: string; detail?: unknown; details?: Record<string, unknown> };
    const message = b.message ?? (Array.isArray(b.detail) ? "Invalid request parameters." : `HTTP ${response.status}`);
    throw new ApiError(response.status, b.code ?? `http_${response.status}`, message, b.details);
  }
  if (body === null) throw new ApiError(response.status, "invalid_response", "The API returned a non-JSON response.");
  return (transform ? transform(body) : body) as T;
}

export async function getJson<T>(path: string, signal?: AbortSignal, init?: RequestInit): Promise<T> {
  const target = isHosted() ? resolve(path, DEFAULT_SEASON) : { url: `${API_BASE}${path}` };
  let response: Response;
  try {
    response = await fetch(target.url, { headers: { Accept: "application/json" }, signal, ...init });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError(0, "api_unreachable", unreachable());
  }
  return parse<T>(response, target.url, target.transform);
}

/**
 * POST to the dynamic API. The operator token travels in a custom header (never a
 * cookie, never stored beyond this browser session). CloudFront's origin access
 * control signs the request to Lambda and needs the body's SHA-256.
 */
export async function postJson<T>(path: string, body: unknown, token?: string): Promise<T> {
  const text = JSON.stringify(body ?? {});
  const headers: Record<string, string> = { Accept: "application/json", "Content-Type": "application/json" };
  if (isHosted()) headers["x-amz-content-sha256"] = await sha256Hex(text);
  if (token) headers["X-Apex-Operator-Token"] = token;
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { method: "POST", headers, body: text });
  } catch {
    throw new ApiError(0, "api_unreachable", unreachable());
  }
  return parse<T>(response, `${API_BASE}${path}`);
}

export interface ApiState<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
}

/**
 * Fetch a path whenever it changes. `null` disables the request (e.g. until a
 * selector has a value). Data from a previous path is never returned; reload()
 * of the same path keeps the current data visible while refetching.
 * `pollMs` re-fetches periodically (used only while a job is active).
 */
export function useApi<T>(path: string | null, pollMs?: number): ApiState<T> {
  // Data is stored with the path it belongs to, so a component never sees the
  // previous request's data for a new path (e.g. driver A's laps after picking driver B).
  const [result, setResult] = useState<{ path: string; data: T } | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState<boolean>(path !== null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (path === null) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    getJson<T>(path, controller.signal)
      .then((value) => setResult({ path, data: value }))
      .catch((err: Error) => {
        if (err.name !== "AbortError") setError(err instanceof ApiError ? err : new ApiError(0, "unknown", err.message));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [path, tick]);

  useEffect(() => {
    if (!pollMs || path === null) return;
    const id = setInterval(() => setTick((t) => t + 1), pollMs);
    return () => clearInterval(id);
  }, [pollMs, path]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const data = result && result.path === path ? result.data : null;
  return { data, error, loading, reload };
}

export type EnvelopeState<T> = ApiState<Envelope<T>>;
