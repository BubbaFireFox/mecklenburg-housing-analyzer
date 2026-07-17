// API error types shared by the client and the UI status surfaces.
//
// The backend applies a config-driven token bucket (ARCHITECTURE.md §"Rate-limited (H1)"), strictest
// on the reveal route. On limit it returns HTTP 429 with a JSON body `{ "detail": ... }` and,
// optionally, a `Retry-After` header (seconds). We model that as a distinct error type so the UI can
// show a calm "you're going too fast" state instead of a generic failure — and, crucially, so we
// DON'T auto-retry into the limit. Respecting the limit is the correct behavior; hammering it is not.

/** Thrown for HTTP 429. Carries the parsed `Retry-After` (seconds) when the header was present. */
export class RateLimitError extends Error {
  readonly kind = "rate-limit";
  /** Seconds to wait, from the `Retry-After` header. `null` if the header was absent/unparseable. */
  readonly retryAfterSeconds: number | null;

  constructor(detail: string, retryAfterSeconds: number | null) {
    super(detail);
    this.name = "RateLimitError";
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

export function isRateLimitError(err: unknown): err is RateLimitError {
  return err instanceof RateLimitError;
}

/** Parse a `Retry-After` header value. Only the delta-seconds form is honored (an HTTP-date form is
 * treated as absent rather than guessed at). Returns null when missing/invalid/non-positive. */
export function parseRetryAfter(headerValue: string | null): number | null {
  if (!headerValue) return null;
  const seconds = Number(headerValue.trim());
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  return Math.ceil(seconds);
}

/** Human phrasing for the wait, e.g. "a moment", "about 30 seconds", "about 2 minutes". Truthful and
 * non-manipulative — no fake countdowns, no urgency theater. */
export function formatRetryWait(retryAfterSeconds: number | null): string {
  if (retryAfterSeconds == null) return "a moment";
  if (retryAfterSeconds <= 5) return "a few seconds";
  if (retryAfterSeconds < 60) return `about ${retryAfterSeconds} seconds`;
  const minutes = Math.round(retryAfterSeconds / 60);
  return `about ${minutes} minute${minutes === 1 ? "" : "s"}`;
}
