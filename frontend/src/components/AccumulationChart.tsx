"use client";

import { useMemo } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { fetchTrends } from "@/lib/api";
import type { AccumulationRow } from "@/lib/types";
import { useAsync } from "@/lib/useAsync";
import { LoadingState, ErrorState, EmptyState } from "./Status";

// Buyer/seller accumulation flow (handoff §4a): net parcels gained/lost per owner-fingerprint over
// the window. Names stay MASKED here — this is an aggregate/flow chart, not an owner directory, so
// there is intentionally no reveal control on the bars. Individuals-only by default.

export default function AccumulationChart() {
  const state = useAsync(fetchTrends, []);

  const data = useMemo(() => {
    if (state.status !== "ready") return [];
    return state.data.accumulation
      .filter((r) => r.entityType === "INDIVIDUAL")
      .slice()
      .sort((a, b) => b.netParcels - a.netParcels)
      .map((r: AccumulationRow) => ({ name: r.ownerMasked, net: r.netParcels }));
  }, [state]);

  if (state.status === "loading") return <LoadingState label="Loading accumulation flow" />;
  if (state.status === "error") return <ErrorState error={state.error} />;
  if (data.length === 0) return <EmptyState note="No accumulation data for this window." />;

  return (
    <figure className="m-0">
      <figcaption className="mb-2 text-xs text-[var(--dim)]">
        Net residential parcels gained (positive) or lost (negative) per masked owner over the
        window. Individuals only.
      </figcaption>
      <div className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
            <CartesianGrid stroke="var(--line)" strokeDasharray="3 3" />
            <XAxis dataKey="name" stroke="var(--dim)" tick={{ fontSize: 11 }} interval={0} />
            <YAxis stroke="var(--dim)" tick={{ fontSize: 12 }} width={40} allowDecimals={false} />
            <Tooltip
              cursor={{ fill: "var(--line)", opacity: 0.3 }}
              contentStyle={{
                background: "var(--panel)",
                border: "1px solid var(--line)",
                borderRadius: 6,
                color: "var(--fg)",
                fontSize: 12,
              }}
            />
            <Bar dataKey="net" isAnimationActive={false}>
              {data.map((d) => (
                <Cell key={d.name} fill={d.net >= 0 ? "var(--accent)" : "var(--dim)"} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}
