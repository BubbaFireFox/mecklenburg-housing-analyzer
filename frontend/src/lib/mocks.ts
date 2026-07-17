// Local mock fixtures so the UI runs before the FastAPI backend is live. Enabled via the
// USE_MOCKS flag in api.ts (NEXT_PUBLIC_USE_MOCKS). Shapes match src/lib/types.ts exactly —
// treat these as the contract the backend must satisfy.
//
// Names here are invented, masked the same way the backend will mask real ones. The single-row
// reveal mock returns an invented full name so the reveal interaction is testable without PII.

import { BUNDLED_DISCLAIMER } from "./disclaimer";
import type {
  AccumulationRow,
  MoverRow,
  MultiHomeRow,
  ParcelCollection,
  RevealResponse,
  TrendBucket,
  TrendsResponse,
  TurnoverResponse,
} from "./types";

// Mock responses carry the same longer `disclaimer` the live API now returns, so the footer and the
// disclaimer store behave identically offline. We reuse the bundled copy (which mirrors the backend
// sections: derived/re-aggregation, acceptable-use, FCRA, appear-in-error, takedown, no-warranty).
const MOCK_DISCLAIMER = BUNDLED_DISCLAIMER;

// --- parcels (a handful around uptown Charlotte, WGS84) ---------------------
// Small square polygons; enough to exercise fill / heatmap / flagged-owner layers.

function square(lng: number, lat: number, d = 0.004): GeoJSON.Polygon {
  return {
    type: "Polygon",
    coordinates: [
      [
        [lng, lat],
        [lng + d, lat],
        [lng + d, lat + d],
        [lng, lat + d],
        [lng, lat],
      ],
    ],
  };
}

export const mockParcels: ParcelCollection = {
  type: "FeatureCollection",
  disclaimer: MOCK_DISCLAIMER,
  features: [
    {
      type: "Feature",
      geometry: square(-80.845, 35.222),
      properties: {
        parcelId: "07310101",
        entityType: "INDIVIDUAL",
        multiHomeTier: null,
        moverFlagged: false,
        pricePerSqft: 142,
      },
    },
    {
      type: "Feature",
      geometry: square(-80.838, 35.226),
      properties: {
        parcelId: "07310102",
        entityType: "INDIVIDUAL",
        multiHomeTier: "3-5",
        moverFlagged: false,
        pricePerSqft: 205,
      },
    },
    {
      type: "Feature",
      geometry: square(-80.851, 35.218),
      properties: {
        parcelId: "07310103",
        entityType: "INDIVIDUAL",
        multiHomeTier: "6+",
        moverFlagged: true,
        pricePerSqft: 318,
      },
    },
    {
      type: "Feature",
      geometry: square(-80.83, 35.214),
      properties: {
        parcelId: "07310104",
        entityType: "ENTITY",
        multiHomeTier: "6+",
        moverFlagged: false,
        pricePerSqft: 271,
      },
    },
    {
      type: "Feature",
      geometry: square(-80.86, 35.23),
      properties: {
        parcelId: "07310105",
        entityType: "INDIVIDUAL",
        multiHomeTier: "2",
        moverFlagged: true,
        pricePerSqft: 176,
      },
    },
    {
      type: "Feature",
      geometry: square(-80.822, 35.234),
      properties: {
        parcelId: "07310106",
        entityType: "INDIVIDUAL",
        multiHomeTier: null,
        moverFlagged: false,
        pricePerSqft: 98,
      },
    },
  ],
};

// --- trends -----------------------------------------------------------------

const AREAS = ["28202", "28203", "28205"];
const PERIODS = ["2024-Q1", "2024-Q2", "2024-Q3", "2024-Q4", "2025-Q1", "2025-Q2"];

function buildBuckets(): TrendBucket[] {
  const out: TrendBucket[] = [];
  const base: Record<string, number> = { "28202": 210, "28203": 165, "28205": 120 };
  AREAS.forEach((area) => {
    PERIODS.forEach((period, i) => {
      const drift = i * (area === "28205" ? 6 : 9);
      out.push({
        area,
        areaKind: "zip",
        period,
        metric: "price_per_sqft",
        value: base[area] + drift,
        sampleSize: 40 + i * 3,
      });
      const vol = 55 - i * 2 + (area === "28202" ? 20 : 0);
      out.push({ area, areaKind: "zip", period, metric: "sales_volume", value: vol, sampleSize: vol });
      const prevVol = i === 0 ? vol : 55 - (i - 1) * 2 + (area === "28202" ? 20 : 0);
      out.push({
        area,
        areaKind: "zip",
        period,
        metric: "velocity",
        value: vol - prevVol,
        sampleSize: vol,
      });
    });
  });
  return out;
}

const mockAccumulation: AccumulationRow[] = [
  { ownerMasked: "R. M█████", ownerId: "own-201", entityType: "INDIVIDUAL", netParcels: 4, windowLabel: "trailing 12mo" },
  { ownerMasked: "T. H███", ownerId: "own-202", entityType: "INDIVIDUAL", netParcels: 3, windowLabel: "trailing 12mo" },
  { ownerMasked: "A. P██████", ownerId: "own-203", entityType: "INDIVIDUAL", netParcels: 2, windowLabel: "trailing 12mo" },
  { ownerMasked: "D. C█████", ownerId: "own-204", entityType: "INDIVIDUAL", netParcels: -2, windowLabel: "trailing 12mo" },
];

export const mockTrends: TrendsResponse = {
  disclaimer: MOCK_DISCLAIMER,
  buckets: buildBuckets(),
  accumulation: mockAccumulation,
  areas: AREAS,
};

// --- multi-home owners ------------------------------------------------------

export const mockMultiHome: MultiHomeRow[] = [
  { ownerId: "own-101", ownerMasked: "J. S█████", tier: "6+", entityType: "INDIVIDUAL", parcelCount: 11, totalAssessedValue: 4230000, geographicSpread: 4 },
  { ownerId: "own-102", ownerMasked: "M. R███████", tier: "6+", entityType: "INDIVIDUAL", parcelCount: 8, totalAssessedValue: 2870000, geographicSpread: 3 },
  { ownerId: "own-103", ownerMasked: "K. W████", tier: "3-5", entityType: "INDIVIDUAL", parcelCount: 5, totalAssessedValue: 1640000, geographicSpread: 2 },
  { ownerId: "own-104", ownerMasked: "L. B██████", tier: "3-5", entityType: "INDIVIDUAL", parcelCount: 4, totalAssessedValue: 1210000, geographicSpread: 2 },
  { ownerId: "own-105", ownerMasked: "S. G████", tier: "3-5", entityType: "INDIVIDUAL", parcelCount: 3, totalAssessedValue: 905000, geographicSpread: 1 },
  { ownerId: "own-106", ownerMasked: "P. N██████", tier: "2", entityType: "INDIVIDUAL", parcelCount: 2, totalAssessedValue: 612000, geographicSpread: 2 },
  { ownerId: "own-107", ownerMasked: "C. D████", tier: "2", entityType: "INDIVIDUAL", parcelCount: 2, totalAssessedValue: 548000, geographicSpread: 1 },
  // An entity row — hidden by default, visible only when the include-entities toggle is on.
  { ownerId: "own-501", ownerMasked: "BLUE████ HOLDINGS LLC", tier: "6+", entityType: "ENTITY", parcelCount: 34, totalAssessedValue: 12800000, geographicSpread: 6 },
];

// --- recent movers (v1: recent-sale proxy) ----------------------------------

export const mockMovers: MoverRow[] = [
  { ownerId: "own-301", ownerMasked: "E. T█████", entityType: "INDIVIDUAL", flagged: true, yearsSinceLastSale: 1.2, lastSaleMonth: "2025-05", recentSaleCount: 3 },
  { ownerId: "own-302", ownerMasked: "N. F███", entityType: "INDIVIDUAL", flagged: true, yearsSinceLastSale: 2.1, lastSaleMonth: "2024-06", recentSaleCount: 3 },
  { ownerId: "own-303", ownerMasked: "O. V██████", entityType: "INDIVIDUAL", flagged: false, yearsSinceLastSale: 6.4, lastSaleMonth: "2020-02", recentSaleCount: 2 },
  { ownerId: "own-304", ownerMasked: "H. L████", entityType: "INDIVIDUAL", flagged: false, yearsSinceLastSale: 8.9, lastSaleMonth: "2017-08", recentSaleCount: 1 },
  { ownerId: "own-305", ownerMasked: "B. A███████", entityType: "INDIVIDUAL", flagged: true, yearsSinceLastSale: 0.9, lastSaleMonth: "2025-08", recentSaleCount: 4 },
];

// --- turnover forecast + tenure (aggregate) ---------------------------------

export const mockTurnover: TurnoverResponse = {
  disclaimer: MOCK_DISCLAIMER,
  method_note:
    "AGGREGATE forecast only — a naive base-rate estimate of the share of an area's homes likely " +
    "to sell in the next year. Not ML, and not a prediction about any individual or household.",
  forecast: [
    { area: "28205", areaKind: "zip", parcelBase: 1420, observedAnnualRate: 0.071, baselineAnnualRate: 0.052, projectedAnnualRate: 0.0615, projectedSales: 87.3, sampleSize: 1420 },
    { area: "28203", areaKind: "zip", parcelBase: 980, observedAnnualRate: 0.058, baselineAnnualRate: 0.049, projectedAnnualRate: 0.0535, projectedSales: 52.4, sampleSize: 980 },
    { area: "28202", areaKind: "zip", parcelBase: 640, observedAnnualRate: 0.049, baselineAnnualRate: 0.041, projectedAnnualRate: 0.045, projectedSales: 28.8, sampleSize: 640 },
    { area: "28204", areaKind: "zip", parcelBase: 510, observedAnnualRate: 0.039, baselineAnnualRate: 0.037, projectedAnnualRate: 0.038, projectedSales: 19.4, sampleSize: 510 },
  ],
  tenure: [
    { label: "0-1 yr", lower: 0, upper: 1, count: 480 },
    { label: "1-3 yr", lower: 1, upper: 3, count: 1120 },
    { label: "3-5 yr", lower: 3, upper: 5, count: 940 },
    { label: "5-10 yr", lower: 5, upper: 10, count: 1360 },
    { label: "10+ yr", lower: 10, upper: null, count: 1750 },
  ],
  areas: ["28202", "28203", "28204", "28205"],
};

// --- single-row reveal ------------------------------------------------------

const REVEAL_NAMES: Record<string, string> = {
  "own-101": "Jordan Sallinger",
  "own-102": "Maria Rodriguez",
  "own-103": "Kevin Wu",
  "own-104": "Lena Brookhart",
  "own-105": "Sam Grady",
  "own-106": "Priya Natarajan",
  "own-107": "Carlos Diaz",
  "own-201": "Rob Mendez",
  "own-202": "Tara Holt",
  "own-203": "Alex Park",
  "own-204": "Dana Cheng",
  "own-301": "Erin Tolliver",
  "own-302": "Noah Fenn",
  "own-303": "Olivia Vasquez",
  "own-304": "Hank Lowe",
  "own-305": "Bianca Amsterdam",
  "own-501": "Bluegrass Holdings LLC",
};

export function mockReveal(ownerId: string): RevealResponse {
  return {
    ownerId,
    ownerFull: REVEAL_NAMES[ownerId] ?? "(name unavailable)",
    disclaimer: MOCK_DISCLAIMER,
  };
}
