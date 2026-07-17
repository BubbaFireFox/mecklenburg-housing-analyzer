"use client";

import { useMemo } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { fetchTrends } from "@/lib/api";
import type { TrendMetric, TrendBucket } from "@/lib/types";
import { useAsync } from "@/lib/useAsync";
import { LoadingState, ErrorState, EmptyState } from "./Status";

// Recharts trend chart (handoff §5, §4a). One line per area, value over period. The backend already
// suppresses small cells; we render exactly what it returns. Colors reuse the design tokens.

const LINE_COLORS = ["var(--accent)", "var(--flag)", "#8bd17c", "#c78bd1", "#d18b8b"];

const METRIC_LABEL: Record<TrendMetric, string> = {
  price_per_sqft: "Median $/sqft",
  sales_volume: "Sales volume",
  velocity: "Velocity (Δ volume)",
};

interface PivotRow {
  period: string;
  [area: string]: string | number;
}

// Pivot flat buckets → one row per period with a column per area, for a multi-line chart.
function pivot(buckets: TrendBucket[], metric: TrendMetric): { rows: PivotRow[]; areas: string[] } {
  const filtered = buckets.filter((b) => b.metric === metric);
  const areas = Array.from(new Set(filtered.map((b) => b.area))).sort();
  const byPeriod = new Map<string, PivotRow>();
  for (const b of filtered) {
    const row = byPeriod.get(b.period) ?? { period: b.period };
    row[b.area] = b.value;
    byPeriod.set(b.period, row);
  }
  const rows = Array.from(byPeriod.values()).sort((a, b) => a.period.localeCompare(b.period));
  return { rows, areas };
}

export default function TrendChart({ metric }: { metric: TrendMetric }) {
  const state = useAsync(fetchTrends, []);

  const { rows, areas } = useMemo(() => {
    if (state.status !== "ready") return { rows: [], areas: [] };
    return pivot(state.data.buckets, metric);
  }, [state, metric]);

  if (state.status === "loading") return <LoadingState label={`Loading ${METRIC_LABEL[metric]}`} />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  if (rows.length === 0) return <EmptyState note="No trend data for this metric." />;

  return (
    <figure className="m-0">
      <figcaption className="sr-only">{METRIC_LABEL[metric]} over time, one line per area</figcaption>
      <div className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
            <CartesianGrid stroke="var(--line)" strokeDasharray="3 3" />
            <XAxis dataKey="period" stroke="var(--dim)" tick={{ fontSize: 12 }} />
            <YAxis stroke="var(--dim)" tick={{ fontSize: 12 }} width={48} />
            <Tooltip
              contentStyle={{
                background: "var(--panel)",
                border: "1px solid var(--line)",
                borderRadius: 6,
                color: "var(--fg)",
                fontSize: 12,
              }}
            />
            <Legend wrapperStyle={{ fontSize: 12, color: "var(--dim)" }} />
            {areas.map((area, i) => (
              <Line
                key={area}
                type="monotone"
                dataKey={area}
                stroke={LINE_COLORS[i % LINE_COLORS.length]}
                strokeWidth={2}
                dot={false}
                isAnimationActive={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}
