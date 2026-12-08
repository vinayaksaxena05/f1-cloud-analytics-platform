import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { DEFAULT_SEASON, useApi, type ApiState } from "../api/client";
import type { Envelope, SeasonsPayload } from "../api/types";

interface SeasonContextValue {
  season: number;
  setSeason: (season: number) => void;
  /** Seasons with published data (AVAILABLE or PARTIAL), newest first. */
  available: number[];
  seasons: ApiState<Envelope<SeasonsPayload>>;
}

const STORAGE_KEY = "apex.season";
const SeasonContext = createContext<SeasonContextValue | null>(null);

function initialSeason(): number {
  const fromUrl = Number(new URLSearchParams(window.location.search).get("season"));
  if (Number.isInteger(fromUrl) && fromUrl >= 2018 && fromUrl <= 2100) return fromUrl;
  const stored = Number(window.localStorage.getItem(STORAGE_KEY));
  return Number.isInteger(stored) && stored >= 2018 ? stored : DEFAULT_SEASON;
}

export function SeasonProvider({ children, pollMs }: { children: ReactNode; pollMs?: number }) {
  const [season, setSeasonState] = useState<number>(initialSeason);
  const seasons = useApi<Envelope<SeasonsPayload>>("/seasons", pollMs);
  const available = useMemo(() => {
    const list = seasons.data?.data.seasons ?? [];
    const ready = list.filter((s) => s.data_status === "AVAILABLE" || s.data_status === "PARTIAL").map((s) => s.season);
    return ready.length ? ready : [DEFAULT_SEASON];
  }, [seasons.data]);
  const setSeason = useCallback((value: number) => {
    setSeasonState(value);
    window.localStorage.setItem(STORAGE_KEY, String(value));
  }, []);
  const value = useMemo(() => ({ season, setSeason, available, seasons }), [season, setSeason, available, seasons]);
  return <SeasonContext.Provider value={value}>{children}</SeasonContext.Provider>;
}

export function useSeason(): SeasonContextValue {
  const value = useContext(SeasonContext);
  if (!value) throw new Error("useSeason must be used inside <SeasonProvider>");
  return value;
}

/** Append the season to a read path (`/races` -> `/races?season=2024`). */
export function withSeason(path: string, season: number): string {
  return `${path}${path.includes("?") ? "&" : "?"}season=${season}`;
}
