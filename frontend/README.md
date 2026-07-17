# Frontend — Mecklenburg Housing Analyzer

Next.js 16 / React 19 / TypeScript strict / Tailwind v4. Three-tab dashboard:

- **/map** — MapLibre GL parcel polygons + trend heatmap + flagged-owner overlay (`MapView`).
- **/tables** — sortable multi-home + frequent-mover tables, owner names masked by default.
- **/charts** — Recharts trends (price/sqft, volume & velocity, accumulation flow).

`/` redirects to `/map`. Tabs live in `src/components/Tabs.tsx`; the shared layout, tabs, and
footer disclaimer are in `src/app/layout.tsx`.

## Data

The frontend only calls the FastAPI backend's precomputed, masked aggregate endpoints via
`src/lib/api.ts`. It never fetches raw owner data or recomputes anything (handoff §5, §6).
Set the backend origin with `NEXT_PUBLIC_API_BASE` (see `.env.example`).

## Scaffold status

Tabs, layout, routing, API client, and placeholder components are in place. `MapView`,
`TrendChart`, and the table/fetch bodies are `TODO` stubs.

## Dev

```bash
npm install
npm run dev
```

> Note: this repo pins a specific Next.js build. Read the guides in
> `node_modules/next/dist/docs/` before writing code — APIs/conventions may differ from older Next.
