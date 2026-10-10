import { useCallback, useEffect, useState } from "react";
import type { Envelope } from "./types";

export const API_BASE = "/api";

/** An error returned by the APEX API ({error, code, message}) or a network failure. */
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

export async function getJson<T>(path: string, signal?: AbortSignal, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { headers: { Accept: "application/json" }, signal, ...init });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError(0, "api_unreachable", "The local APEX API is not reachable. Is scripts/run-apex.ps1 running?");
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // fall through: non-JSON body is reported below
  }
  if (!response.ok) {
    const b = (body ?? {}) as { code?: string; message?: string; detail?: unknown };
    const message = b.message ?? (Array.isArray(b.detail) ? "Invalid request parameters." : `HTTP ${response.status}`);
    throw new ApiError(response.status, b.code ?? `http_${response.status}`, message);
  }
  if (body === null) throw new ApiError(response.status, "invalid_response", "The API returned a non-JSON response.");
  return body as T;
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
 */
export function useApi<T>(path: string | null): ApiState<T> {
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

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const data = result && result.path === path ? result.data : null;
  return { data, error, loading, reload };
}

export type EnvelopeState<T> = ApiState<Envelope<T>>;
