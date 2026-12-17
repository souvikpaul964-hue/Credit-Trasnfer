import { ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Card, EmptyState } from "./ui";

/**
 * Shared Recharts theme — single source for chart colours (matching the
 * Tailwind @theme tokens in index.css), axis styling and tooltip chrome so
 * every page renders charts consistently.
 */
export const CHART_COLORS = {
  wine: "#7a2436",
  wineSoft: "#a33b52",
  ochre: "#b8860b",
  ochreSoft: "#d4a538",
  sage: "#3d6b5a",
  sageSoft: "#5a8f7a",
  ink: "#1a2332",
  inkSoft: "#3d4a5c",
  inkFaint: "#6b7789",
  rule: "#d4cbb8",
  danger: "#9b2c2c",
  paperDeep: "#efe7d7",
} as const;

/** Categorical palette (sage, ochre, wine, ink-soft, sage-soft, wine-soft) */
export const PALETTE = [
  CHART_COLORS.sage,
  CHART_COLORS.ochre,
  CHART_COLORS.wine,
  CHART_COLORS.inkSoft,
  CHART_COLORS.sageSoft,
  CHART_COLORS.wineSoft,
];

export const AXIS_TICK = {
  fill: CHART_COLORS.inkFaint,
  fontSize: 11,
  fontFamily: "Spline Sans Mono, monospace",
};

export function ChartTooltip({
  active,
  payload,
  label,
  labelFormatter,
  formatter,
}: {
  active?: boolean;
  payload?: any[];
  label?: any;
  labelFormatter?: (l: any) => string;
  formatter?: (value: any, name: any) => [string, string];
}) {
  if (!active || !payload || payload.length === 0) return null;
  return (
    <div className="card rounded-sm px-3 py-2 text-xs shadow-md border border-rule">
      {label !== undefined && (
        <p className="font-semibold text-ink mb-1">
          {labelFormatter ? labelFormatter(label) : String(label)}
        </p>
      )}
      {payload.map((entry, i) => {
        const val = formatter ? formatter(entry.value, entry.name) : [String(entry.value), String(entry.name)];
        return (
          <p key={i} className="text-ink-soft flex items-center gap-2">
            <span
              className="inline-block w-2.5 h-2.5 rounded-sm shrink-0"
              style={{ background: entry.color || entry.fill || CHART_COLORS.wine }}
              aria-hidden
            />
            <span>{val[1]}</span>
            <span className="mono font-semibold text-ink ml-auto pl-3">{val[0]}</span>
          </p>
        );
      })}
    </div>
  );
}

/** Card wrapper giving every chart a title, subtitle and fixed height. */
export function ChartCard({
  title,
  subtitle,
  height = 240,
  children,
  className = "",
  titleExtra,
}: {
  title: string;
  subtitle?: string;
  height?: number;
  children: ReactNode;
  className?: string;
  titleExtra?: ReactNode;
}) {
  return (
    <Card
      className={className}
      title={title}
      titleExtra={
        titleExtra ?? (subtitle ? <span className="text-xs text-ink-faint max-w-md text-right">{subtitle}</span> : undefined)
      }
    >
      <div style={{ height }} className="w-full">
        {children}
      </div>
    </Card>
  );
}

/** Horizontal bars comparing named numeric values (component scores etc.). */
export function HorizontalScoreBars({
  data,
  max = 1,
  color = CHART_COLORS.wine,
  height = 200,
  valueLabel = "Score",
  formatter,
}: {
  data: { name: string; value: number | null }[];
  max?: number;
  color?: string;
  height?: number;
  valueLabel?: string;
  formatter?: (v: number) => string;
}) {
  const rows = data.filter((d) => typeof d.value === "number" && Number.isFinite(d.value));
  if (rows.length === 0) {
    return (
      <div className="h-full flex items-center justify-center">
        <EmptyState message="No numeric component scores available — required evidence is missing." />
      </div>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={rows} layout="vertical" margin={{ top: 4, right: 48, bottom: 4, left: 8 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={CHART_COLORS.rule} horizontal={false} />
        <XAxis type="number" domain={[0, max]} tick={AXIS_TICK} stroke={CHART_COLORS.rule} label={{ value: valueLabel, position: "insideBottom", offset: -2, fill: CHART_COLORS.inkFaint, fontSize: 11 }} />
        <YAxis type="category" dataKey="name" tick={{ ...AXIS_TICK, fontSize: 10 }} width={110} stroke={CHART_COLORS.rule} />
        <Tooltip
          cursor={{ fill: "rgba(212,203,184,0.25)" }}
          content={
            <ChartTooltip
              formatter={(v, n) => [formatter ? formatter(Number(v)) : String(v), String(n)]}
            />
          }
        />
        <Bar dataKey="value" name={valueLabel} fill={color} radius={[0, 2, 2, 0]} barSize={14}>
          {rows.map((r, i) => (
            <Cell key={i} fill={color} fillOpacity={0.55 + 0.45 * (r.value! / max)} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Grouped vertical bars — method comparison across metrics. */
export function GroupedBarChart({
  data,
  series,
  height = 260,
  yDomain = [0, 1],
  yLabel,
  xLabel,
  formatter,
}: {
  data: any[];
  series: { key: string; name: string; color: string }[];
  height?: number;
  yDomain?: [number, number];
  yLabel?: string;
  xLabel?: string;
  formatter?: (v: number, name: string) => string;
}) {
  if (data.length === 0) {
    return (
      <div className="h-full flex items-center justify-center">
        <EmptyState message="No comparable metrics for this split." />
      </div>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} margin={{ top: 8, right: 12, bottom: 28, left: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={CHART_COLORS.rule} vertical={false} />
        <XAxis dataKey="name" tick={AXIS_TICK} stroke={CHART_COLORS.rule} label={xLabel ? { value: xLabel, position: "insideBottom", offset: -18, fill: CHART_COLORS.inkFaint, fontSize: 11 } : undefined} />
        <YAxis domain={yDomain} tick={AXIS_TICK} stroke={CHART_COLORS.rule} label={yLabel ? { value: yLabel, angle: -90, position: "insideLeft", fill: CHART_COLORS.inkFaint, fontSize: 11 } : undefined} />
        <Tooltip
          cursor={{ fill: "rgba(212,203,184,0.25)" }}
          content={<ChartTooltip formatter={(v, n) => [formatter ? formatter(Number(v), String(n)) : String(v), String(n)]} />}
        />
        <Legend wrapperStyle={{ fontSize: 11, fontFamily: "Spline Sans, sans-serif" }} />
        {series.map((s) => (
          <Bar key={s.key} dataKey={s.key} name={s.name} fill={s.color} radius={[2, 2, 0, 0]} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Donut/pie for category distributions (≤6 categories). */
export function DistributionPie({
  data,
  height = 240,
  nameKey = "name",
  valueKey = "value",
  onSliceClick,
}: {
  data: { name: string; value: number }[];
  height?: number;
  nameKey?: string;
  valueKey?: string;
  onSliceClick?: (name: string) => void;
}) {
  const rows = data.filter((d) => d.value > 0);
  if (rows.length === 0) {
    return (
      <div className="h-full flex items-center justify-center">
        <EmptyState message="No data recorded yet." />
      </div>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={height}>
      <PieChart>
        <Pie
          data={rows}
          dataKey={valueKey}
          nameKey={nameKey}
          outerRadius={80}
          innerRadius={38}
          label={({ name, percent }) => `${name} ${(percent * 100).toFixed(0)}%`}
          labelLine={false}
          onClick={(slice: any) => {
            if (onSliceClick) onSliceClick(String(slice[nameKey]));
          }}
          style={{ cursor: onSliceClick ? "pointer" : "default" }}
        >
          {rows.map((_, i) => (
            <Cell key={i} fill={PALETTE[i % PALETTE.length]} stroke={CHART_COLORS.rule} />
          ))}
        </Pie>
        <Tooltip content={<ChartTooltip formatter={(v, n) => [String(v), String(n)]} />} />
        <Legend wrapperStyle={{ fontSize: 11 }} />
      </PieChart>
    </ResponsiveContainer>
  );
}

/** Simple vertical bar chart for counts (single series). */
export function CountBarChart({
  data,
  color = CHART_COLORS.wine,
  height = 220,
  yLabel,
  xLabel,
  onBarClick,
}: {
  data: { name: string; value: number }[];
  color?: string;
  height?: number;
  yLabel?: string;
  xLabel?: string;
  onBarClick?: (name: string) => void;
}) {
  if (data.length === 0) {
    return (
      <div className="h-full flex items-center justify-center">
        <EmptyState message="No data recorded yet." />
      </div>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} margin={{ top: 8, right: 12, bottom: 28, left: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={CHART_COLORS.rule} vertical={false} />
        <XAxis dataKey="name" tick={{ ...AXIS_TICK, fontSize: 10 }} stroke={CHART_COLORS.rule} label={xLabel ? { value: xLabel, position: "insideBottom", offset: -18, fill: CHART_COLORS.inkFaint, fontSize: 11 } : undefined} />
        <YAxis allowDecimals={false} tick={AXIS_TICK} stroke={CHART_COLORS.rule} label={yLabel ? { value: yLabel, angle: -90, position: "insideLeft", fill: CHART_COLORS.inkFaint, fontSize: 11 } : undefined} />
        <Tooltip
          cursor={{ fill: "rgba(212,203,184,0.25)" }}
          content={<ChartTooltip formatter={(v, n) => [String(v), String(n)]} />}
        />
        <Bar
          dataKey="value"
          name="Count"
          fill={color}
          radius={[2, 2, 0, 0]}
          onClick={(entry: any) => onBarClick && onBarClick(String(entry.name))}
          style={{ cursor: onBarClick ? "pointer" : "default" }}
        />
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Human-readable evaluation method labels (backend method keys → display). */
export const METHOD_LABELS: Record<string, string> = {
  baseline_title: "Baseline A — title lexical",
  baseline_semantic: "Baseline B — semantic",
  proposed_multifactor: "Proposed — multi-factor (Eq. 5)",
  baseline_a_title_lexical: "Baseline A — title lexical",
  baseline_b_semantic: "Baseline B — semantic",
  proposed_multi_factor: "Proposed — multi-factor (Eq. 5)",
};

export function methodLabel(key: string): string {
  return METHOD_LABELS[key] ?? key.replace(/_/g, " ");
}

export const SPLIT_LABELS: Record<string, string> = {
  development: "Development",
  validation: "Validation",
  heldout_test: "Held-out test",
};

export function splitLabel(key: string): string {
  return SPLIT_LABELS[key] ?? key.replace(/_/g, " ");
}

/** Consistent colours for the three evaluation methods across charts. */
export const METHOD_COLORS: Record<string, string> = {
  baseline_title: CHART_COLORS.inkSoft,
  baseline_a_title_lexical: CHART_COLORS.inkSoft,
  baseline_semantic: CHART_COLORS.ochre,
  baseline_b_semantic: CHART_COLORS.ochre,
  proposed_multifactor: CHART_COLORS.wine,
  proposed_multi_factor: CHART_COLORS.wine,
};

export function methodColor(key: string): string {
  return METHOD_COLORS[key] ?? CHART_COLORS.inkSoft;
}
