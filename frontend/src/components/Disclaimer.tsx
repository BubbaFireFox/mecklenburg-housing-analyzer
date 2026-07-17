"use client";

// Persistent footer disclaimer (handoff §6, ARCHITECTURE.md §API contract).
//
// The backend's `disclaimer` string grew substantially — it now covers derived/re-aggregation,
// acceptable-use (no harassment / stalking / discriminatory targeting), an FCRA notice ("not a
// consumer report / not for FCRA-covered eligibility decisions"), an "individuals may appear in
// error" line, a takedown / opt-out contact, and the county's no-warranty language.
//
// This component renders whatever the API returned VERBATIM and IN FULL — it is never truncated,
// clamped, or collapsed behind a "read more". The layout is a normal flowing footer that grows to
// fit the text. Until an API response arrives (offline, mocks, or first paint) it renders the
// bundled fallback from disclaimer.ts, which mirrors the same sections and carries the placeholder
// takedown contact (see the TODO in disclaimer.ts — replace before launch).

import { useDisclaimer } from "@/lib/disclaimer";

export default function Disclaimer() {
  const text = useDisclaimer();
  return (
    <footer
      // aria-label so screen readers announce this region as the legal notice, not just "footer".
      aria-label="Legal notice and acceptable-use terms"
      className="mt-12 border-t border-[var(--line)] pt-4 text-xs leading-relaxed text-[var(--dim)]"
    >
      {/* whitespace-pre-line preserves any paragraph breaks the backend sends; break-words keeps a
          long unbroken token (e.g. a URL) from overflowing. No line-clamp — full text always. */}
      <p className="max-w-prose whitespace-pre-line break-words">{text}</p>
    </footer>
  );
}
