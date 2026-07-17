// Display formatting helpers. Kept dependency-free (no date/number libs) for a small surface.

export function currency(value: number | null): string {
  if (value == null) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(value);
}

export function number(value: number, fractionDigits = 0): string {
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(value);
}

export function years(value: number): string {
  // Below a year, "0.0 yr" reads as "no information". Show months instead so a days-/weeks-old
  // sale is legible (e.g. "3 mo", "<1 mo") rather than collapsing to 0.0.
  if (value >= 0 && value < 1) {
    const months = Math.round(value * 12);
    return months <= 0 ? "<1 mo" : `${months} mo`;
  }
  return `${number(value, 1)} yr`;
}

/** Share as a percentage, e.g. 0.175 -> "17.5%". */
export function percent(value: number, fractionDigits = 1): string {
  return `${number(value * 100, fractionDigits)}%`;
}

/** ISO date (YYYY-MM-DD) -> "Mon YYYY", e.g. "2026-07-09" -> "Jul 2026". Null-safe. */
export function monthYear(iso: string | null): string {
  if (!iso) return "—";
  // Parse the date parts directly (no Date() timezone shifting for a plain calendar date).
  const [y, m] = iso.split("-");
  const monthIdx = Number(m) - 1;
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  if (!y || Number.isNaN(monthIdx) || monthIdx < 0 || monthIdx > 11) return iso;
  return `${MONTHS[monthIdx]} ${y}`;
}

/** Median of a numeric array; NaN for empty input (callers guard). */
export function median(values: number[]): number {
  if (values.length === 0) return NaN;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
}
