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
import { fetchTurnover } from "@/lib/api";
import type { TurnoverRow } from "@/lib/types";
import { useAsync } from "@/lib/useAsync";
import { number, percent } from "@/lib/format";
import { Panel } from "./Panel";
import { LoadingState, ErrorState, EmptyState } from "./Status";

// AGGREGATE turnover forecast + tenure distribution (mission-aligned prediction). This is the
// honest answer to "predict moves": a per-ZIP SHARE of homes likely to change hands, and the
// distribution of how long homes have been held — never a per-person/per-family prediction, which
// the backend does not expose (C3 no-reverse-search) and v1 data cannot support. One fetch feeds
// both charts.

const MAX_AREAS = 15; // keep the forecast bar chart legible

function ForecastTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ payload: TurnoverRow }>;
}) {
  if (!active || !payload?.length) return null;
  const r = payload[0].payload;
  return (
    <div className="rounded border border-[var(--line)] bg-[var(--panel)] p-2 text-xs text-[var(--fg)]">
      <div className="font-medium">ZIP {r.area}</div>
      <div>Projected turnover: {percent(r.projectedAnnualRate)}/yr</div>
      <div className="text-[var(--dim)]">Recent (observed): {percent(r.observedAnnualRate)}/yr</div>
      <div className="text-[var(--dim)]">Long-run baseline: {percent(r.baselineAnnualRate)}/yr</div>
      <div className="text-[var(--dim)]">
        ≈ {number(r.projectedSales)} of {number(r.parcelBase)} homes next year
      </div>
    </div>
  );
}

export default function TurnoverSection() {
  const state = useAsync(fetchTurnover, []);

  const forecast = useMemo(
    () => (state.status === "ready" ? state.data.forecast.slice(0, MAX_AREAS) : []),
    [state],
  );
  const tenure = useMemo(
    () => (state.status === "ready" ? state.data.tenure : []),
    [state],
  );

  if (state.status === "loading") return <LoadingState label="Loading turnover forecast" />;
  if (state.status === "error") return <ErrorState error={state.error} />;

  const note = state.status === "ready" ? state.data.method_note : undefined;

  return (
    <div className="grid gap-6">
      <Panel title="Projected annual turnover by ZIP (aggregate forecast)">
        {note && (
          <p className="mb-3 rounded border border-[var(--line)] bg-[var(--bg)] px-3 py-2 text-xs text-[var(--dim)]">
            {note}
          </p>
        )}
        {forecast.length === 0 ? (
          <EmptyState note="No turnover forecast available (areas below the small-cell floor are suppressed)." />
        ) : (
          <figure className="m-0">
            <figcaption className="sr-only">
              Projected share of homes likely to sell in the next year, by ZIP
            </figcaption>
            <div className="h-80 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={forecast} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
                  <CartesianGrid stroke="var(--line)" strokeDasharray="3 3" />
                  <XAxis dataKey="area" stroke="var(--dim)" tick={{ fontSize: 12 }} interval={0} angle={-40} textAnchor="end" height={56} />
                  <YAxis
                    stroke="var(--dim)"
                    tick={{ fontSize: 12 }}
                    width={52}
                    tickFormatter={(v: number) => percent(v, 0)}
                  />
                  <Tooltip content={<ForecastTooltip />} cursor={{ fill: "var(--line)", opacity: 0.3 }} />
                  <Bar dataKey="projectedAnnualRate" radius={[3, 3, 0, 0]} isAnimationActive={false}>
                    {forecast.map((r) => (
                      <Cell key={r.area} fill="var(--accent)" />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          </figure>
        )}
      </Panel>

      <Panel title="How long since homes last sold (tenure distribution)">
        <p className="mb-3 rounded border border-[var(--line)] bg-[var(--bg)] px-3 py-2 text-xs text-[var(--dim)]">
          Aggregate count of <strong>individually-owned homes with a recorded sale</strong>, by years
          since that sale — the honest, non-identifying view of tenure. This replaces a single
          &ldquo;years since sale&rdquo; number, which collapses to 0.0 when the freshest sales are only
          days old.
        </p>
        {tenure.length === 0 ? (
          <EmptyState note="No tenure data." />
        ) : (
          <figure className="m-0">
            <figcaption className="sr-only">Homes by tenure band</figcaption>
            <div className="h-72 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={tenure} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
                  <CartesianGrid stroke="var(--line)" strokeDasharray="3 3" />
                  <XAxis dataKey="label" stroke="var(--dim)" tick={{ fontSize: 12 }} />
                  <YAxis stroke="var(--dim)" tick={{ fontSize: 12 }} width={52} tickFormatter={(v: number) => number(v)} />
                  <Tooltip
                    contentStyle={{
                      background: "var(--panel)",
                      border: "1px solid var(--line)",
                      borderRadius: 6,
                      color: "var(--fg)",
                      fontSize: 12,
                    }}
                    formatter={(v: number) => [number(v), "homes"]}
                    cursor={{ fill: "var(--line)", opacity: 0.3 }}
                  />
                  <Bar dataKey="count" radius={[3, 3, 0, 0]} isAnimationActive={false}>
                    {tenure.map((b) => (
                      <Cell key={b.label} fill="var(--flag)" />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          </figure>
        )}
      </Panel>
    </div>
  );
}
