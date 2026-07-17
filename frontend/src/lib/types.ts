// Domain types matching the FastAPI aggregate contract (ARCHITECTURE.md §"Key interfaces",
// handoff §5). The backend serves PRECOMPUTED, MASKED aggregates; these types describe what
// crosses the wire. Owner names arrive masked; a full name only ever arrives via an explicit,
// per-row reveal request (never in bulk) — see `RevealResponse`.

export type EntityType = "INDIVIDUAL" | "ENTITY";

export type MultiHomeTier = "2" | "3-5" | "6+";

export type TrendMetric = "price_per_sqft" | "sales_volume" | "velocity";

/** Granularity of a trend area bucket. */
export type AreaKind = "zip" | "neighborhood";

// --- /api/parcels/geo -------------------------------------------------------
// GeoJSON FeatureCollection (WGS84 / EPSG:4326). Each feature carries only the
// precomputed flags the map needs — no raw owner strings.

export interface ParcelFeatureProps {
  parcelId: string;
  entityType: EntityType;
  /** Multi-home tier of the owning fingerprint, or null if not flagged. */
  multiHomeTier: MultiHomeTier | null;
  /** Whether the owning fingerprint is flagged as a frequent mover. */
  moverFlagged: boolean;
  /** Median price/sqft for the parcel's area bucket, drives the heatmap. Null if unknown. */
  pricePerSqft: number | null;
}

export type ParcelFeature = GeoJSON.Feature<GeoJSON.Polygon | GeoJSON.MultiPolygon, ParcelFeatureProps>;

export type ParcelCollection = GeoJSON.FeatureCollection<
  GeoJSON.Polygon | GeoJSON.MultiPolygon,
  ParcelFeatureProps
> & {
  /** County no-warranty + acceptable-use + FCRA + takedown language (carried on the FeatureCollection). */
  disclaimer?: string;
};

// --- /api/trends ------------------------------------------------------------

export interface TrendBucket {
  area: string;
  areaKind: AreaKind;
  /** ISO-ish period label, e.g. "2025-Q1" or "2025-06". */
  period: string;
  metric: TrendMetric;
  value: number;
  /** Cell size behind the aggregate; the backend suppresses small cells, but keep it visible. */
  sampleSize: number;
}

/** Net parcels gained/lost per owner-fingerprint over the window (handoff §4a accumulation flow). */
export interface AccumulationRow {
  ownerMasked: string;
  ownerId: string;
  entityType: EntityType;
  netParcels: number;
  windowLabel: string;
}

export interface TrendsResponse {
  /** County no-warranty + acceptable-use + FCRA + takedown language. Rendered verbatim in the
   * persistent footer; every aggregate response carries it. */
  disclaimer?: string;
  buckets: TrendBucket[];
  accumulation: AccumulationRow[];
  /** Areas present in the payload, for the area selector. */
  areas: string[];
}

// --- aggregate-first envelopes (owner routes) -------------------------------
// The owner list routes wrap rows in {disclaimer, summary, owners|movers}. api.ts unwraps the rows
// for the tables but lifts the disclaimer into the shared store first (see api.ts / disclaimer.ts).

export interface MultiHomeEnvelope {
  disclaimer?: string;
  summary?: unknown;
  owners: MultiHomeRow[];
}

export interface MoversEnvelope {
  disclaimer?: string;
  summary?: unknown;
  method_note?: string;
  movers: MoverRow[];
}

// --- /api/owners/multi ------------------------------------------------------

export interface MultiHomeRow {
  /** Stable opaque id for this fingerprint. Used to request a single-row reveal. */
  ownerId: string;
  ownerMasked: string; // masked by default, e.g. "J. S█████"
  tier: MultiHomeTier;
  entityType: EntityType;
  parcelCount: number;
  totalAssessedValue: number | null;
  /** Rough geographic spread of the holdings (e.g. count of distinct ZIPs). */
  geographicSpread: number;
}

// --- /api/owners/movers -----------------------------------------------------
// v1: derived from last-sale-date, labeled recent-sale, NOT full hold-time history.

export interface MoverRow {
  ownerId: string;
  ownerMasked: string;
  entityType: EntityType;
  flagged: boolean;
  /** v1 proxy: years since most recent sale. Labeled recent-sale, not verified hold time. */
  yearsSinceLastSale: number;
  /** Most-recent sale MONTH (YYYY-MM), or null. Coarsened to month on the wire (data
   * minimization); shown instead of collapsing a days-old sale to "0.0 years". */
  lastSaleMonth: string | null;
  /** Count of sale events observed for this fingerprint in the recent window. */
  recentSaleCount: number;
}

// --- /api/trends/turnover ---------------------------------------------------
// AGGREGATE prediction surface: a per-ZIP turnover rate and a tenure distribution. Never a
// per-person/per-family move prediction (C3 no-reverse-search + acceptable-use). See turnover.py.

/** One ZIP's naive base-rate turnover forecast. All fields are area aggregates, no owner identity. */
export interface TurnoverRow {
  area: string;
  areaKind: AreaKind;
  /** Housing-stock denominator: distinct parcels in the ZIP. */
  parcelBase: number;
  /** Recent-window turnover rate (share of homes/yr). */
  observedAnnualRate: number;
  /** Long-run average turnover rate (share of homes/yr). */
  baselineAnnualRate: number;
  /** Blended forecast: projected share of homes that sell per year. */
  projectedAnnualRate: number;
  /** Projected sales over the forecast horizon. */
  projectedSales: number;
  sampleSize: number;
}

/** One band of the aggregate years-since-last-sale histogram (a non-identifying count). */
export interface TenureBucket {
  label: string;
  lower: number;
  upper: number | null; // null = open-ended top band
  count: number;
}

export interface TurnoverResponse {
  disclaimer?: string;
  /** Labels this as an aggregate, naive base-rate forecast — not ML, not per-individual. */
  method_note?: string;
  forecast: TurnoverRow[];
  tenure: TenureBucket[];
  areas: string[];
}

// --- single-row reveal (handoff §6) ----------------------------------------
// The ONLY path that returns an unmasked name, one owner at a time, on explicit request.

export interface RevealResponse {
  ownerId: string;
  ownerFull: string;
  disclaimer?: string;
}
