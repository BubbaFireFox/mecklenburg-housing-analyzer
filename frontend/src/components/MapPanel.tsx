"use client";

import { useMemo, useState } from "react";
import MapView, { type MapFilters } from "./MapView";
import EntityToggle from "./EntityToggle";
import AggregateStrip, { type Stat } from "./AggregateStrip";
import { LoadingState, ErrorState } from "./Status";
import { fetchParcelsGeo } from "@/lib/api";
import { useAsync } from "@/lib/useAsync";
import { number } from "@/lib/format";

// Map tab shell (handoff §5): owns the layer/entity filter state, leads with aggregate parcel
// counts, and renders the MapLibre view. Defaults to INDIVIDUAL entities with an auditable toggle.

function stats(features: GeoJSON.Feature[], includeEntities: boolean): Stat[] {
  const visible = includeEntities
    ? features
    : features.filter((f) => f.properties?.entityType === "INDIVIDUAL");
  const flagged = visible.filter(
    (f) => f.properties?.multiHomeTier === "3-5" || f.properties?.multiHomeTier === "6+",
  ).length;
  const movers = visible.filter((f) => f.properties?.moverFlagged).length;
  return [
    { label: "Parcels shown", value: number(visible.length), hint: includeEntities ? "all types" : "individuals" },
    { label: "Multi-home flagged", value: number(flagged), hint: "tier 3–5 / 6+" },
    { label: "Recent-mover flagged", value: number(movers) },
  ];
}

export default function MapPanel() {
  const state = useAsync(fetchParcelsGeo, []);
  const [includeEntities, setIncludeEntities] = useState(false);
  const [showHeatmap, setShowHeatmap] = useState(true);
  const [showFlagged, setShowFlagged] = useState(true);

  const filters: MapFilters = useMemo(
    () => ({ includeEntities, showHeatmap, showFlagged }),
    [includeEntities, showHeatmap, showFlagged],
  );

  if (state.status === "loading") return <LoadingState label="Loading parcels" />;
  if (state.status === "error") return <ErrorState error={state.error} />;

  return (
    <div>
      <AggregateStrip stats={stats(state.data.features, includeEntities)} />

      <div className="mb-3 flex flex-wrap items-center gap-x-6 gap-y-2">
        <EntityToggle id="map-entities" includeEntities={includeEntities} onChange={setIncludeEntities} />
        <LayerToggle id="map-heatmap" label="Price/sqft heatmap" checked={showHeatmap} onChange={setShowHeatmap} />
        <LayerToggle id="map-flagged" label="Flagged multi-home overlay" checked={showFlagged} onChange={setShowFlagged} />
      </div>

      <MapView filters={filters} />

      <Legend />
    </div>
  );
}

function LayerToggle({
  id,
  label,
  checked,
  onChange,
}: {
  id: string;
  label: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  return (
    <label htmlFor={id} className="inline-flex cursor-pointer items-center gap-2 text-sm text-[var(--fg)]">
      <input
        id={id}
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="h-4 w-4 accent-[var(--accent)]"
      />
      {label}
    </label>
  );
}

function Legend() {
  const ramp = [
    { c: "#3b6ea5", l: "$120" },
    { c: "#5aa9e6", l: "$200" },
    { c: "#e0a458", l: "$280" },
    { c: "#e05858", l: "$360+" },
  ];
  return (
    <div className="mt-3 flex flex-wrap items-center gap-x-6 gap-y-2 text-xs text-[var(--dim)]">
      <div className="flex items-center gap-2">
        <span>Price/sqft:</span>
        {ramp.map((r) => (
          <span key={r.l} className="inline-flex items-center gap-1">
            <span className="inline-block h-3 w-3 rounded-sm" style={{ background: r.c }} aria-hidden="true" />
            {r.l}
          </span>
        ))}
      </div>
      <div className="flex items-center gap-3">
        <span className="inline-flex items-center gap-1">
          <span className="inline-block h-3 w-3 rounded-sm border-2" style={{ borderColor: "#e0a458" }} aria-hidden="true" />
          Tier 3–5
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="inline-block h-3 w-3 rounded-sm border-2" style={{ borderColor: "#e05858" }} aria-hidden="true" />
          Tier 6+
        </span>
      </div>
    </div>
  );
}
