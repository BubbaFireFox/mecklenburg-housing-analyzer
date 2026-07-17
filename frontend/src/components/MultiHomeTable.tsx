"use client";

import { useMemo, useState } from "react";
import { fetchMultiHome } from "@/lib/api";
import type { MultiHomeRow } from "@/lib/types";
import { useAsync } from "@/lib/useAsync";
import { currency, number } from "@/lib/format";
import SortableTable, { type Column } from "./SortableTable";
import AggregateStrip, { type Stat } from "./AggregateStrip";
import RevealName from "./RevealName";
import TierBadge from "./TierBadge";
import EntityToggle from "./EntityToggle";
import { LoadingState, ErrorState, EmptyState } from "./Status";

// Multi-property owners table. Leads with aggregates; names masked with per-row reveal; defaults
// to INDIVIDUAL with an auditable include-entities toggle (handoff §3, §6, §4b).

function stats(rows: MultiHomeRow[]): Stat[] {
  const tier6 = rows.filter((r) => r.tier === "6+").length;
  const tier35 = rows.filter((r) => r.tier === "3-5").length;
  const totalParcels = rows.reduce((sum, r) => sum + r.parcelCount, 0);
  return [
    { label: "Flagged owners", value: number(rows.length), hint: "distinct fingerprints" },
    { label: "6+ tier", value: number(tier6) },
    { label: "3–5 tier", value: number(tier35) },
    { label: "Parcels held", value: number(totalParcels), hint: "sum across flagged owners" },
  ];
}

export default function MultiHomeTable() {
  const state = useAsync(fetchMultiHome, []);
  const [includeEntities, setIncludeEntities] = useState(false);

  const rows = useMemo(() => {
    if (state.status !== "ready") return [];
    return includeEntities ? state.data : state.data.filter((r) => r.entityType === "INDIVIDUAL");
  }, [state, includeEntities]);

  const columns: Column<MultiHomeRow>[] = [
    {
      key: "owner",
      header: "Owner",
      cell: (r) => <RevealName ownerId={r.ownerId} masked={r.ownerMasked} />,
      sortValue: (r) => r.ownerMasked,
    },
    {
      key: "entity",
      header: "Type",
      cell: (r) => (
        <span className={r.entityType === "ENTITY" ? "text-[var(--flag)]" : "text-[var(--dim)]"}>
          {r.entityType === "ENTITY" ? "Entity" : "Individual"}
        </span>
      ),
      sortValue: (r) => r.entityType,
    },
    { key: "tier", header: "Tier", cell: (r) => <TierBadge tier={r.tier} />, sortValue: (r) => r.parcelCount },
    { key: "parcels", header: "Parcels", cell: (r) => number(r.parcelCount), sortValue: (r) => r.parcelCount, align: "right" },
    {
      key: "assessed",
      header: "Total assessed",
      cell: (r) => currency(r.totalAssessedValue),
      sortValue: (r) => r.totalAssessedValue ?? -1,
      align: "right",
    },
    {
      key: "spread",
      header: "Geo spread",
      cell: (r) => `${number(r.geographicSpread)} ZIP${r.geographicSpread === 1 ? "" : "s"}`,
      sortValue: (r) => r.geographicSpread,
      align: "right",
    },
  ];

  if (state.status === "loading") return <LoadingState label="Loading multi-property owners" />;
  if (state.status === "error") return <ErrorState error={state.error} />;

  return (
    <div>
      <AggregateStrip stats={stats(rows)} />
      <div className="mb-3">
        <EntityToggle id="multi-entities" includeEntities={includeEntities} onChange={setIncludeEntities} />
      </div>
      {rows.length === 0 ? (
        <EmptyState note="No owners match the current filter." />
      ) : (
        <SortableTable
          caption="Multi-property owners, sortable by any column"
          columns={columns}
          rows={rows}
          rowKey={(r) => r.ownerId}
          initialSort={{ key: "parcels", dir: "desc" }}
        />
      )}
    </div>
  );
}
