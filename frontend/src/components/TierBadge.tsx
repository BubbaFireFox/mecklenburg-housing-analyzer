import type { MultiHomeTier } from "@/lib/types";

// Visual tier label for multi-home owners. Color is a hint, never the sole signal — the tier text
// itself is always present (accessibility: not color-alone).

const STYLES: Record<MultiHomeTier, string> = {
  "2": "border-[var(--line)] text-[var(--dim)]",
  "3-5": "border-[var(--flag)] text-[var(--flag)]",
  "6+": "border-[var(--accent)] text-[var(--accent)]",
};

export default function TierBadge({ tier }: { tier: MultiHomeTier }) {
  return (
    <span
      className={`inline-block rounded border px-1.5 py-0.5 text-xs font-medium ${STYLES[tier]}`}
      aria-label={`Tier: ${tier} parcels`}
    >
      {tier}
    </span>
  );
}
