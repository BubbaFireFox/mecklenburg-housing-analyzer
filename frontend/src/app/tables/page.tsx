import { Panel } from "@/components/Panel";
import MultiHomeTable from "@/components/MultiHomeTable";
import MoversTable from "@/components/MoversTable";

// Tables tab (handoff §5): sortable multi-home + recent-mover tables. Owner names MASKED by
// default with a per-row reveal (handoff §6). Each table leads with aggregate summary numbers.
export default function TablesTab() {
  return (
    <div className="grid gap-6">
      <Panel title="Multi-property owners (individuals)">
        <p className="mb-3 text-sm text-[var(--dim)]">
          Tiered 2 / 3–5 / 6+ residential parcels. Names masked; reveal is per-row and opt-in.
          Aggregates lead; entities are excluded by default but toggleable for audit.
        </p>
        <MultiHomeTable />
      </Panel>

      <Panel title="Recent movers (individuals)">
        <p className="mb-3 text-sm text-[var(--dim)]">
          v1 flags owners by how recently they last sold. Interval-based median hold time follows
          once deed history is ingested.
        </p>
        <MoversTable />
      </Panel>
    </div>
  );
}
