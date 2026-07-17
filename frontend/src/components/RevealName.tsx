"use client";

import { useState } from "react";
import { revealOwner } from "@/lib/api";
import { isRateLimitError, formatRetryWait } from "@/lib/errors";

// Per-row owner-name reveal (handoff §6). Masked by default; a full name is fetched ONE ROW AT A
// TIME only on explicit user action, and can be re-hidden. There is no bulk reveal anywhere in the
// UI, and no full name is requested until the user clicks. The reveal is fully reversible.
//
// Reveal carries the STRICTEST rate limit (H1). On a 429 we show a calm inline "going too fast"
// message using Retry-After, and we do NOT auto-retry — the user re-clicks when ready. Respecting
// the limit is deliberate (anti-enumeration of the one unmask path), not a nag.

type Phase =
  | { state: "masked" }
  | { state: "loading" }
  | { state: "revealed"; name: string }
  | { state: "error"; message: string }
  | { state: "rate-limited"; message: string };

export default function RevealName({
  ownerId,
  masked,
}: {
  ownerId: string;
  masked: string;
}) {
  const [phase, setPhase] = useState<Phase>({ state: "masked" });

  async function reveal() {
    setPhase({ state: "loading" });
    try {
      const res = await revealOwner(ownerId);
      setPhase({ state: "revealed", name: res.ownerFull });
    } catch (e) {
      if (isRateLimitError(e)) {
        setPhase({
          state: "rate-limited",
          message: `Too fast — try again in ${formatRetryWait(e.retryAfterSeconds)}.`,
        });
        return;
      }
      setPhase({ state: "error", message: e instanceof Error ? e.message : "reveal failed" });
    }
  }

  if (phase.state === "revealed") {
    return (
      <span className="inline-flex items-center gap-2">
        <span className="font-medium text-[var(--fg)]">{phase.name}</span>
        <button
          type="button"
          onClick={() => setPhase({ state: "masked" })}
          className="text-xs text-[var(--dim)] underline underline-offset-2 hover:text-[var(--fg)]"
          aria-label={`Hide name, show masked ${masked} again`}
        >
          hide
        </button>
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-2">
      <span className="font-mono tracking-tight text-[var(--fg)]" aria-label="owner name masked">
        {masked}
      </span>
      {phase.state === "error" ? (
        <span className="text-xs text-[var(--flag)]" role="alert">
          {phase.message}
        </span>
      ) : null}
      {phase.state === "rate-limited" ? (
        // Expected condition, not a failure: role="status" (polite), muted color, no red alert.
        <span className="text-xs text-[var(--dim)]" role="status">
          {phase.message}
        </span>
      ) : null}
      <button
        type="button"
        onClick={reveal}
        disabled={phase.state === "loading"}
        className="text-xs text-[var(--accent)] underline underline-offset-2 hover:text-[var(--fg)] disabled:opacity-60"
        aria-label={`Reveal full name for owner shown as ${masked}`}
      >
        {phase.state === "loading" ? "revealing…" : "reveal"}
      </button>
    </span>
  );
}
