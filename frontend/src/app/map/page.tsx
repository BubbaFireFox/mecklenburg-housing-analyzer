import { Panel } from "@/components/Panel";
import MapPanel from "@/components/MapPanel";

// Map tab (handoff §5): MapLibre GL parcel polygons + price/sqft heatmap + flagged multi-home
// overlay. Only geometry joined to precomputed tiers/flags is sent to the map — no owner names.
export default function MapTab() {
  return (
    <Panel title="Parcel map">
      <p className="mb-4 text-sm text-[var(--dim)]">
        Parcel polygons from POLARIS, shaded by price per square foot, with a distinct overlay for
        flagged multi-home parcels. No raw owner data reaches the map — only geometry joined to
        precomputed tiers and flags. Entities are excluded by default; the toggle is auditable.
      </p>
      <MapPanel />
    </Panel>
  );
}
