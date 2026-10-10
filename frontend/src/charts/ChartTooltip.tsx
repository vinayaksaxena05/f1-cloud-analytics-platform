import type { TooltipProps } from "recharts";

type Formatter = (value: number, name: string) => string;

/** Theme-aware tooltip: label in secondary ink, swatch carries identity, values in mono. */
export function ChartTooltip(props: TooltipProps<number, string> & { labelFormat?: (label: unknown) => string; valueFormat?: Formatter }) {
  const { active, payload, label, labelFormat, valueFormat } = props;
  if (!active || !payload || payload.length === 0) return null;
  return (
    <div className="chart-tooltip">
      <div className="t-title">{labelFormat ? labelFormat(label) : String(label)}</div>
      {payload.map((entry) => (
        <div className="t-row" key={String(entry.dataKey)}>
          <span><span className="swatch" style={{ background: entry.color }} />{entry.name}</span>
          <span className="mono">
            {entry.value === null || entry.value === undefined ? "—"
              : valueFormat ? valueFormat(Number(entry.value), String(entry.name)) : String(entry.value)}
          </span>
        </div>
      ))}
    </div>
  );
}

export const axisProps = {
  stroke: "var(--axis)",
  tickLine: false,
  tick: { fill: "var(--text-3)", fontSize: 11 },
} as const;
