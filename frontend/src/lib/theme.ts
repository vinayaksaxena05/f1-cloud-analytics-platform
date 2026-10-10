import { useCallback, useEffect, useState } from "react";

export type Theme = "dark" | "light";
const STORAGE_KEY = "apex-theme";

/** Dark by default; the choice persists in localStorage. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => {
    // ?theme=light|dark overrides (handy for screenshots and demos), else the saved choice.
    const requested = typeof location !== "undefined" ? new URLSearchParams(location.search).get("theme") : null;
    if (requested === "light" || requested === "dark") return requested;
    const saved = typeof localStorage !== "undefined" ? localStorage.getItem(STORAGE_KEY) : null;
    return saved === "light" ? "light" : "dark";
  });
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem(STORAGE_KEY, theme);
  }, [theme]);
  const toggle = useCallback(() => setTheme((t) => (t === "dark" ? "light" : "dark")), []);
  return [theme, toggle];
}

/** CSS custom properties are the single source of colour; charts reference them directly. */
export const css = (name: string) => `var(--${name})`;

export const SERIES = ["series-1", "series-2", "series-3", "series-4", "series-5"].map(css);

const COMPOUNDS: Record<string, string> = {
  SOFT: "tyre-soft", MEDIUM: "tyre-medium", HARD: "tyre-hard", INTERMEDIATE: "tyre-inter", WET: "tyre-wet",
};
export const compoundColor = (compound: string | null | undefined) => css(COMPOUNDS[compound ?? ""] ?? "tyre-unknown");
export const compoundLetter = (compound: string | null | undefined) =>
  ({ SOFT: "S", MEDIUM: "M", HARD: "H", INTERMEDIATE: "I", WET: "W" } as Record<string, string>)[compound ?? ""] ?? "?";
