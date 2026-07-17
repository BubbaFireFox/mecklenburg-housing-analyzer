// Honest loading / error / empty / rate-limited states (mission: loading states inform, they don't
// perform). Static text with aria-live, not a spinner theatre.

import { isRateLimitError, formatRetryWait } from "@/lib/errors";

export function LoadingState({ label = "Loading data" }: { label?: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex min-h-32 items-center justify-center text-sm text-[var(--dim)]"
    >
      {label}…
    </div>
  );
}

// Friendly rate-limit surface (H1). We do NOT auto-retry — the user (or a manual Retry) decides,
// which respects the limit instead of hammering it. Copy is calm and truthful: no fake countdown,
// no urgency theater, and we only quote a wait time when the server actually sent Retry-After.
export function RateLimitState({
  retryAfterSeconds,
  onRetry,
}: {
  retryAfterSeconds: number | null;
  onRetry?: () => void;
}) {
  const wait = formatRetryWait(retryAfterSeconds);
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex min-h-32 flex-col items-center justify-center gap-2 text-sm text-[var(--dim)]"
    >
      <span className="text-[var(--fg)]">You&apos;re going a little fast.</span>
      <span>Please wait {wait} and try again.</span>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="rounded border border-[var(--line)] px-3 py-1 text-[var(--fg)] hover:border-[var(--accent)]"
        >
          Try again
        </button>
      ) : null}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  // A 429 is a distinct, expected condition — show the calm rate-limit surface, not a red alert.
  if (isRateLimitError(error)) {
    return <RateLimitState retryAfterSeconds={error.retryAfterSeconds} onRetry={onRetry} />;
  }
  return (
    <div
      role="alert"
      className="flex min-h-32 flex-col items-center justify-center gap-2 text-sm text-[var(--flag)]"
    >
      <span>Could not load: {error.message}</span>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="rounded border border-[var(--line)] px-3 py-1 text-[var(--fg)] hover:border-[var(--accent)]"
        >
          Retry
        </button>
      ) : null}
    </div>
  );
}

export function EmptyState({ note }: { note: string }) {
  return (
    <div className="flex min-h-32 items-center justify-center rounded border border-dashed border-[var(--line)] text-sm text-[var(--dim)]">
      {note}
    </div>
  );
}
