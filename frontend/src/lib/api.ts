// Thin client for the FastAPI backend. The backend serves PRECOMPUTED, MASKED aggregates
// (handoff §5, §6) — the frontend never fetches raw owner data in bulk or recomputes anything.
//
// Mock toggle: set NEXT_PUBLIC_USE_MOCKS=true (default when no API base is configured) to run the
// full UI against local fixtures in src/lib/mocks.ts before the backend is live. Flip it off (or
// leave NEXT_PUBLIC_API_BASE set) to hit the real endpoints. With NEXT_PUBLIC_USE_MOCKS=false and
// NEXT_PUBLIC_API_BASE set, the owner fetchers unwrap the aggregate-first envelopes (`.owners` /
// `.movers`) and the trends fetcher reads `{buckets, accumulation, areas}` directly.
//
// Two cross-cutting behaviors live here so every route inherits them:
//   1. Rate limiting (H1): a 429 becomes a typed RateLimitError carrying `Retry-After`. We do NOT
//      auto-retry — respecting the limit is the point (anti-enumeration, not an engagement lever).
//   2. Disclaimer capture: every response carries the (now-longer) `disclaimer`; we push it into the
//      shared store (disclaimer.ts) so the persistent footer renders it verbatim.

import { setDisclaimer } from "./disclaimer";
import { RateLimitError, parseRetryAfter } from "./errors";
import {
  mockMovers,
  mockMultiHome,
  mockParcels,
  mockReveal,
  mockTrends,
  mockTurnover,
} from "./mocks";
import type {
  MoverRow,
  MoversEnvelope,
  MultiHomeEnvelope,
  MultiHomeRow,
  ParcelCollection,
  RevealResponse,
  TrendsResponse,
  TurnoverResponse,
} from "./types";

export * from "./types";
export { RateLimitError, isRateLimitError, formatRetryWait } from "./errors";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

// Use mocks when explicitly asked, or when no backend origin was configured at build time.
export const USE_MOCKS =
  process.env.NEXT_PUBLIC_USE_MOCKS === "true" ||
  (process.env.NEXT_PUBLIC_USE_MOCKS !== "false" && !process.env.NEXT_PUBLIC_API_BASE);

// Pull `disclaimer` off any response envelope and hand it to the shared store (footer reads it).
// Narrow, side-effect-only, and tolerant of shapes that omit the field.
function captureDisclaimer(body: unknown): void {
  if (body && typeof body === "object" && "disclaimer" in body) {
    const d = (body as { disclaimer?: unknown }).disclaimer;
    if (typeof d === "string") setDisclaimer(d);
  }
}

async function getJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { Accept: "application/json", ...init?.headers },
  });

  // Rate limit (H1): surface a typed error with Retry-After. No auto-retry — we respect the limit.
  if (res.status === 429) {
    const retryAfter = parseRetryAfter(res.headers.get("Retry-After"));
    let detail = "Rate limit reached.";
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      // Non-JSON 429 body; keep the default detail.
    }
    throw new RateLimitError(detail, retryAfter);
  }

  if (!res.ok) {
    throw new Error(`GET ${path} failed: ${res.status} ${res.statusText}`);
  }

  const body = (await res.json()) as T;
  captureDisclaimer(body);
  return body;
}

// Small delay so mock loading states are visible during development, mirroring a real round-trip.
// Mock responses also feed the disclaimer store so the footer behaves identically offline.
function mock<T>(value: T): Promise<T> {
  return new Promise((resolve) =>
    setTimeout(() => {
      captureDisclaimer(value);
      resolve(value);
    }, 120),
  );
}

export async function fetchParcelsGeo(): Promise<ParcelCollection> {
  if (USE_MOCKS) return mock(mockParcels);
  return getJson<ParcelCollection>("/api/parcels/geo");
}

export async function fetchTrends(): Promise<TrendsResponse> {
  if (USE_MOCKS) return mock(mockTrends);
  // Trends is already envelope-shaped: {disclaimer, buckets, accumulation, areas}.
  return getJson<TrendsResponse>("/api/trends");
}

// Aggregate turnover forecast + tenure distribution (mission-aligned prediction). This is a
// per-AREA rate and a non-identifying histogram — there is intentionally no per-person "when will
// this family move" fetcher, and the backend exposes no such route (C3).
export async function fetchTurnover(): Promise<TurnoverResponse> {
  if (USE_MOCKS) return mock(mockTurnover);
  return getJson<TurnoverResponse>("/api/trends/turnover");
}

// The owner endpoints wrap their rows in an aggregate-first envelope
// ({disclaimer, summary, owners|movers}) so the summary leads the payload (handoff §6). The
// tables want just the rows, so we unwrap here — the disclaimer is lifted into the shared store by
// getJson before we drop the envelope, and the summary is recomputed client-side from the rows for
// display, so nothing is lost.
export async function fetchMultiHome(): Promise<MultiHomeRow[]> {
  if (USE_MOCKS) return mock(mockMultiHome);
  const body = await getJson<MultiHomeEnvelope>("/api/owners/multi");
  return body.owners;
}

export async function fetchMovers(): Promise<MoverRow[]> {
  if (USE_MOCKS) return mock(mockMovers);
  const body = await getJson<MoversEnvelope>("/api/owners/movers");
  return body.movers;
}

// Single-row reveal — the ONLY path that returns an unmasked name, one owner at a time, on
// explicit user request (handoff §6). There is intentionally no bulk-unmask fetcher. This route has
// the strictest rate limit; a 429 here surfaces as a RateLimitError the reveal control shows inline.
export async function revealOwner(ownerId: string): Promise<RevealResponse> {
  if (USE_MOCKS) return mock(mockReveal(ownerId));
  return getJson<RevealResponse>(`/api/owners/${encodeURIComponent(ownerId)}/reveal`, {
    method: "POST",
  });
}

export { API_BASE };
