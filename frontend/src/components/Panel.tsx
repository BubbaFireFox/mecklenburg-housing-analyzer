// Shared card wrapper for tab content + a placeholder empty state used during scaffolding.

export function Panel({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded border border-[var(--line)] bg-[var(--panel)] p-5">
      <h2 className="mb-3 text-sm font-medium text-[var(--fg)]">{title}</h2>
      {children}
    </section>
  );
}

export function Placeholder({ note }: { note: string }) {
  return (
    <div className="flex min-h-40 items-center justify-center rounded border border-dashed border-[var(--line)] text-sm text-[var(--dim)]">
      {note}
    </div>
  );
}
