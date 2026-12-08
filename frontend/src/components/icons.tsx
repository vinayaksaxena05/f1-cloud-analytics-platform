// Minimal inline icon set (stroke icons, 24x24 grid) - no icon font dependency.
const base = { fill: "none", stroke: "currentColor", strokeWidth: 1.8, strokeLinecap: "round" as const, strokeLinejoin: "round" as const };

export const IconOverview = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><rect x="3" y="3" width="7" height="9" rx="1.5" /><rect x="14" y="3" width="7" height="5" rx="1.5" /><rect x="14" y="12" width="7" height="9" rx="1.5" /><rect x="3" y="16" width="7" height="5" rx="1.5" /></svg>
);
export const IconTelemetry = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><path d="M3 17l4-6 4 3 4-8 6 9" /><path d="M3 21h18" /></svg>
);
export const IconRace = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><path d="M5 21V4" /><path d="M5 4h12l-2 4 2 4H5" /></svg>
);
export const IconPipeline = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><circle cx="5" cy="6" r="2" /><circle cx="19" cy="6" r="2" /><circle cx="12" cy="18" r="2" /><path d="M7 6h10M6 8l5 8M18 8l-5 8" /></svg>
);
export const IconDatasets = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5" /><path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6" /></svg>
);
export const IconSun = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>
);
export const IconMoon = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><path d="M21 12.8A9 9 0 1 1 11.2 3 7 7 0 0 0 21 12.8z" /></svg>
);
export const IconRefresh = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><path d="M21 12a9 9 0 1 1-2.6-6.4" /><path d="M21 3v6h-6" /></svg>
);
export const IconSeasons = () => (
  <svg viewBox="0 0 24 24" {...base} aria-hidden><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M3 10h18M8 3v4M16 3v4" /><path d="M8 15h3M13 15h3" /></svg>
);
