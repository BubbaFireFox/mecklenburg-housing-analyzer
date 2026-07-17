"use client";

// Shared disclaimer store.
//
// Every aggregate API response carries a `disclaimer` string (ARCHITECTURE.md §API contract). The
// backend recently GREW this string substantially — it now bundles: derived / re-aggregation
// language, acceptable-use (no harassment / stalking / discriminatory targeting), an FCRA notice
// ("not a consumer report / not for FCRA-covered eligibility decisions"), an
// "individuals may appear in error" line, a takedown / opt-out contact, and the county's
// no-warranty language.
//
// The persistent footer must render whatever the API returns VERBATIM and in full — never
// truncated. But the footer lives in the server-rendered layout and no request has resolved on
// first paint (and mocks/offline never hit the network). So we keep a tiny client store: the API
// fetchers push the latest `disclaimer` they saw here, and the footer subscribes. Until a real
// string arrives we render the BUNDLED_DISCLAIMER fallback below so the legal text is always on
// screen.
//
// This is deliberately a plain module-level store + React external-store subscription rather than a
// context provider: the disclaimer is set from inside plain async fetchers (not React components),
// so a module store is the honest fit and avoids threading a provider through every fetch path.

import { useSyncExternalStore } from "react";

// ---------------------------------------------------------------------------
// TODO(kirk): BEFORE PUBLIC LAUNCH — replace this placeholder with a REAL, monitored takedown /
// opt-out mailbox. The backend currently also emits `takedown@example.org` as a placeholder; this
// bundled fallback must match whatever the backend ships. `example.org` is reserved-for-docs and is
// NOT monitored — shipping it would silently drop legitimate opt-out / takedown requests, which is a
// mission and legal (Ch. 15C / opt-out) failure. Do not invent an address; wire the real one in
// both places (backend disclaimer + this fallback) together.
export const TAKEDOWN_CONTACT_PLACEHOLDER = "takedown@example.org";

// Bundled fallback shown before/without an API response (offline, mocks, or first paint). Kept in
// sync with the backend's disclaimer sections so the offline copy is not weaker than the live one.
// When the API returns its own `disclaimer`, that string wins and is rendered verbatim.
export const BUNDLED_DISCLAIMER = [
  "Data is public record from Mecklenburg County GIS (POLARIS) and the Register of Deeds. It is " +
    "provided as-is, may contain errors, and carries no warranty of accuracy, completeness, or " +
    "fitness for any purpose. Figures shown are derived and re-aggregated from that source data; " +
    "they are not official county records.",
  "Acceptable use: this tool surfaces market-level ownership patterns. It may not be used to " +
    "harass, stalk, intimidate, or target any individual, or to make discriminatory decisions " +
    "about any person. Individuals may appear here in error.",
  "This is not a consumer report and this service is not a consumer reporting agency. Do not use " +
    "it for any eligibility decision covered by the Fair Credit Reporting Act (FCRA) — including " +
    "credit, insurance, employment, or housing/tenant screening.",
  `To request removal or opt out, contact ${TAKEDOWN_CONTACT_PLACEHOLDER}.`,
  "Owner names are masked by default; this tool leads with aggregates, not named individuals.",
].join(" ");

let current: string | null = null;
const listeners = new Set<() => void>();

/** Called by the API fetchers with the `disclaimer` from a response. No-ops on empty strings so a
 * route that omits it can't blank out the footer. */
export function setDisclaimer(next: string | null | undefined): void {
  if (!next || next === current) return;
  current = next;
  for (const l of listeners) l();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): string | null {
  return current;
}

// Server render + first client render have no API response yet, so both fall back to the bundled
// copy — identical on both sides, so no hydration mismatch.
function getServerSnapshot(): string | null {
  return null;
}

/** Latest disclaimer seen from the API, or the bundled fallback until one arrives. Always non-empty. */
export function useDisclaimer(): string {
  const live = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  return live ?? BUNDLED_DISCLAIMER;
}

// Test/reset seam.
export function __resetDisclaimer(): void {
  current = null;
  for (const l of listeners) l();
}
