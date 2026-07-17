"use client";

import { useMemo, useState } from "react";
import { fetchMovers } from "@/lib/api";
import type { MoverRow } from "@/lib/types";
import { useAsync } from "@/lib/useAsync";
import { number, years, median, monthYear } from "@/lib/format";
import SortableTable, { type Column } from "./SortableTable";
import AggregateStrip, { type Stat } from "./AggregateStrip";
import RevealName from "./RevealName";
import EntityToggle from "./EntityToggle";
import { LoadingState, ErrorState, EmptyState } from "./Status";

// Recent-movers table (handoff §4c v1). IMPORTANT: v1 sources this from last-sale-date, so it is a
// recent-sale proxy, NOT verified hold-time history. The UI labels it as such and never claims more
// than the data supports. Masked names + per-row reveal; INDIVIDUAL default with auditable toggle.

function stats(rows: MoverRow[]): Stat[] {
  const flagged = rows.filter((r) => r.flagged);
  const med = flagged.length ? median(flagged.map((r) => r.yearsSinceLastSale)) : NaN;
  return [
    { label: "Owners shown", value: number(rows.length) },
    { label: "Flagged recent", value: number(flagged.length), hint: "recent-sale proxy" },
    {
      label: "Median yrs since sale",
      value: Number.isNaN(med) ? "—" : years(med),
      hint: "flagged owners",
    },
  ];
}

export default function MoversTable() {
  const state = useAsync(fetchMovers, []);
  const [includeEntities, setIncludeEntities] = useState(false);

  const rows = useMemo(() => {
    if (state.status !== "ready") return [];
    return includeEntities ? state.data : state.data.filter((r) => r.entityType === "INDIVIDUAL");
  }, [state, includeEntities]);

  const columns: Column<MoverRow>[] = [
    {
      key: "owner",
      header: "Owner",
      cell: (r) => <RevealName ownerId={r.ownerId} masked={r.ownerMasked} />,
      sortValue: (r) => r.ownerMasked,
    },
    {
      key: "flagged",
      header: "Flag",
      cell: (r) =>
        r.flagged ? (
          <span className="text-[var(--flag)]">Recent-sale</span>
        ) : (
          <span className="text-[var(--dim)]">—</span>
        ),
      sortValue: (r) => (r.flagged ? 1 : 0),
    },
    {
      key: "lastSale",
      header: "Last sale",
      cell: (r) => monthYear(r.lastSaleMonth),
      // Sort by the YYYY-MM string (sorts chronologically); a null (no recorded month) becomes ""
      // and sorts first ascending / last descending — fine, movers always have a sale month.
      sortValue: (r) => r.lastSaleMonth ?? "",
      align: "right",
    },
    {
      key: "yearsSince",
      header: "Time since",
      cell: (r) => years(r.yearsSinceLastSale),
      sortValue: (r) => r.yearsSinceLastSale,
      align: "right",
    },
    {
      key: "saleCount",
      header: "Recent sales",
      cell: (r) => number(r.recentSaleCount),
      sortValue: (r) => r.recentSaleCount,
      align: "right",
    },
  ];

  if (state.status === "loading") return <LoadingState label="Loading recent movers" />;
  if (state.status === "error") return <ErrorState error={state.error} />;

  return (
    <div>
      <p className="mb-3 rounded border border-[var(--line)] bg-[var(--bg)] px-3 py-2 text-xs text-[var(--dim)]">
        v1 note: this is derived from the most recent sale date only — a <em>recent-sale</em>{" "}
        indicator, not verified hold-time history. Full buy→sell hold times arrive once Register of
        Deeds history is ingested.
      </p>
      <AggregateStrip stats={stats(rows)} />
      <div className="mb-3">
        <EntityToggle id="movers-entities" includeEntities={includeEntities} onChange={setIncludeEntities} />
      </div>
      {rows.length === 0 ? (
        <EmptyState note="No owners match the current filter." />
      ) : (
        <SortableTable
          caption="Recent movers, sortable by any column"
          columns={columns}
          rows={rows}
          rowKey={(r) => r.ownerId}
          initialSort={{ key: "yearsSince", dir: "asc" }}
        />
      )}
    </div>
  );
}
