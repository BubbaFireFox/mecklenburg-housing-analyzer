// Aggregate-first summary strip (handoff §6): every view leads with counts / medians ABOVE any
// named individuals. Purely presentational — the numbers are computed by the caller from the same
// masked payload.

export interface Stat {
  label: string;
  value: string;
  hint?: string;
}

export default function AggregateStrip({ stats }: { stats: Stat[] }) {
  return (
    <dl className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
      {stats.map((s) => (
        <div key={s.label} className="rounded border border-[var(--line)] bg-[var(--bg)] px-3 py-2">
          <dt className="text-xs text-[var(--dim)]">{s.label}</dt>
          <dd className="mt-0.5 text-lg font-semibold text-[var(--fg)] tabular-nums">{s.value}</dd>
          {s.hint ? <dd className="text-xs text-[var(--dim)]">{s.hint}</dd> : null}
        </div>
      ))}
    </dl>
  );
}
