"use client";

// Include-entities toggle. Default views filter to INDIVIDUAL (handoff §3 "default views filter to
// INDIVIDUAL"); this switch makes entities queryable so the filter is auditable and reversible.
// A plain checkbox — honest control, no pre-checked opt-in, fully reversible.

export default function EntityToggle({
  includeEntities,
  onChange,
  id,
}: {
  includeEntities: boolean;
  onChange: (next: boolean) => void;
  id: string;
}) {
  return (
    <label htmlFor={id} className="inline-flex cursor-pointer items-center gap-2 text-sm text-[var(--fg)]">
      <input
        id={id}
        type="checkbox"
        checked={includeEntities}
        onChange={(e) => onChange(e.target.checked)}
        className="h-4 w-4 accent-[var(--accent)]"
      />
      <span>
        Include entities (LLCs, trusts, corps)
        <span className="ml-1 text-[var(--dim)]">— default is individuals only</span>
      </span>
    </label>
  );
}
