"use client";

import { useEffect, useRef } from "react";
import maplibregl, { type Map as MlMap, type ExpressionSpecification } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { fetchParcelsGeo } from "@/lib/api";
import type { ParcelCollection } from "@/lib/types";

// MapLibre GL parcel map (handoff §5). Renders /api/parcels/geo (GeoJSON, WGS84) with three layers:
//   1. parcel fill — a price/sqft heatmap ramp (trend layer)
//   2. flagged multi-home overlay — distinct outline for tier 3-5 / 6+ owners
//   3. parcel outline — thin base border
// The map carries ONLY geometry + precomputed flags. No owner names are sent to or rendered on the
// map, so there is no reveal control here — consistent with aggregate-first, mask-by-default (§6).
//
// Open, keyless raster basemap (OSM). Respects prefers-reduced-motion for camera moves.

const SOURCE_ID = "parcels";
const CHARLOTTE_CENTER: [number, number] = [-80.843, 35.224];

export interface MapFilters {
  includeEntities: boolean;
  showHeatmap: boolean;
  showFlagged: boolean;
}

const OSM_STYLE: maplibregl.StyleSpecification = {
  version: 8,
  sources: {
    osm: {
      type: "raster",
      tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
      tileSize: 256,
      attribution: "© OpenStreetMap contributors",
    },
  },
  layers: [{ id: "osm", type: "raster", source: "osm" }],
};

// Price/sqft color ramp for the heatmap-style fill (low → high).
const HEATMAP_FILL: ExpressionSpecification = [
  "interpolate",
  ["linear"],
  ["coalesce", ["get", "pricePerSqft"], 0],
  0,
  "#334155",
  120,
  "#3b6ea5",
  200,
  "#5aa9e6",
  280,
  "#e0a458",
  360,
  "#e05858",
];

// Entity filter: default excludes ENTITY features (handoff §3). Applied to every parcel layer.
function entityFilter(includeEntities: boolean): ExpressionSpecification | boolean {
  return includeEntities ? true : ["==", ["get", "entityType"], "INDIVIDUAL"];
}

export default function MapView({ filters }: { filters: MapFilters }) {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MlMap | null>(null);
  const loadedRef = useRef(false);

  // Initialize the map once.
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;

    const prefersReducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const map = new maplibregl.Map({
      container: containerRef.current,
      style: OSM_STYLE,
      center: CHARLOTTE_CENTER,
      zoom: 12,
      attributionControl: { compact: true },
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    mapRef.current = map;

    map.on("load", async () => {
      let data: ParcelCollection;
      try {
        data = await fetchParcelsGeo();
      } catch {
        return; // fetch failure is surfaced by the page-level status; map just stays basemap-only
      }
      if (!mapRef.current) return;

      map.addSource(SOURCE_ID, { type: "geojson", data });

      // 1. Heatmap-style price/sqft fill.
      map.addLayer({
        id: "parcel-heat",
        type: "fill",
        source: SOURCE_ID,
        paint: { "fill-color": HEATMAP_FILL, "fill-opacity": 0.55 },
      });

      // 2. Flagged multi-home overlay — distinct thick outline for tiers 3-5 / 6+.
      map.addLayer({
        id: "parcel-flagged",
        type: "line",
        source: SOURCE_ID,
        filter: ["in", ["get", "multiHomeTier"], ["literal", ["3-5", "6+"]]],
        paint: {
          "line-color": [
            "match",
            ["get", "multiHomeTier"],
            "6+",
            "#e05858",
            "#e0a458", // 3-5
          ],
          "line-width": 3,
        },
      });

      // 3. Base parcel outline.
      map.addLayer({
        id: "parcel-outline",
        type: "line",
        source: SOURCE_ID,
        paint: { "line-color": "#262a30", "line-width": 0.5 },
      });

      loadedRef.current = true;
      applyFilters(map, filters);

      // Fit to the parcel extent (skip the fly animation under reduced motion).
      const b = new maplibregl.LngLatBounds();
      for (const f of data.features) {
        const geom = f.geometry;
        const rings = geom.type === "Polygon" ? geom.coordinates : geom.coordinates.flat();
        for (const ring of rings) for (const [lng, lat] of ring) b.extend([lng, lat]);
      }
      if (!b.isEmpty()) {
        map.fitBounds(b, { padding: 40, animate: !prefersReducedMotion, maxZoom: 15 });
      }

      // Click a parcel → popup with FLAGS ONLY (no owner name).
      map.on("click", "parcel-heat", (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        const p = feat.properties as Record<string, unknown>;
        const tier = p.multiHomeTier ? `Tier ${p.multiHomeTier}` : "Not multi-home flagged";
        const mover = p.moverFlagged === true || p.moverFlagged === "true" ? "Yes" : "No";
        const pps = p.pricePerSqft == null ? "—" : `$${p.pricePerSqft}/sqft`;
        new maplibregl.Popup({ closeButton: true })
          .setLngLat(e.lngLat)
          .setHTML(
            `<div style="font:12px system-ui;color:#111;min-width:160px">
               <strong>Parcel ${String(p.parcelId ?? "")}</strong><br/>
               ${String(p.entityType ?? "")}<br/>
               ${tier}<br/>Recent mover: ${mover}<br/>${pps}
             </div>`,
          )
          .addTo(map);
      });
      map.on("mouseenter", "parcel-heat", () => (map.getCanvas().style.cursor = "pointer"));
      map.on("mouseleave", "parcel-heat", () => (map.getCanvas().style.cursor = ""));
    });

    return () => {
      map.remove();
      mapRef.current = null;
      loadedRef.current = false;
    };
    // Init once; filter changes handled by the effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Re-apply filters/visibility when controls change.
  useEffect(() => {
    const map = mapRef.current;
    if (map && loadedRef.current) applyFilters(map, filters);
  }, [filters]);

  return (
    <div
      ref={containerRef}
      role="application"
      aria-label="Parcel map of Mecklenburg County. Fill color shows price per square foot; thick outlines mark multi-home flagged parcels. Owner names are not shown on the map."
      className="h-[480px] w-full overflow-hidden rounded border border-[var(--line)]"
    />
  );
}

function applyFilters(map: MlMap, filters: MapFilters) {
  const ef = entityFilter(filters.includeEntities);

  if (map.getLayer("parcel-heat")) {
    map.setFilter("parcel-heat", ef === true ? null : ef);
    map.setLayoutProperty("parcel-heat", "visibility", filters.showHeatmap ? "visible" : "none");
  }
  if (map.getLayer("parcel-outline")) {
    map.setFilter("parcel-outline", ef === true ? null : ef);
  }
  if (map.getLayer("parcel-flagged")) {
    const flaggedBase: ExpressionSpecification = ["in", ["get", "multiHomeTier"], ["literal", ["3-5", "6+"]]];
    const combined: ExpressionSpecification =
      ef === true ? flaggedBase : ["all", flaggedBase, ef];
    map.setFilter("parcel-flagged", combined);
    map.setLayoutProperty("parcel-flagged", "visibility", filters.showFlagged ? "visible" : "none");
  }
}
