<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset=".github/images/cover.jpg">
  <source type="image/avif" srcset=".github/images/cover.avif">
  <img src=".github/images/cover.webp" width="100%" alt="NYC Housing Normalizer: which homes sold for less than they should have?">
</picture>

<p align="center">Which homes sold for less than they should have?</p>

<p align="center"><a href="https://nychousing.jasonindata.com"><b>nychousing.jasonindata.com</b></a></p>

<p align="center">
  <a href="https://nychousing.jasonindata.com"><img src=".github/images/map.jpg" width="100%" alt="The map zoomed in on Bedford-Stuyvesant, with one recent sale open and compared with the price the model expected"></a>
</p>

A Zillow-style map of NYC residential **sales** priced against a transparent
hedonic model. Each point's color is the residual `log(sale_price) -
log(expected_price)`: green points are priced **below** what the model expects
for those traits (size, age, transit, neighborhood, time of sale), red points
above. Layers include subway lines from MTA GTFS so you can see what's
plausibly within walking distance.

This is an **open-data MVP**: it shows recent sales, not live for-sale or rental
inventory. The Phase 2 plan is to plug in a listing feed via the same pipeline.

## UI development (Bolt.new, StackBlitz, and similar)

The browser UI lives under [`web/`](web/). It expects to be served over HTTP with
GeoJSON and JSON siblings next to `index.html` (for example `unified.geojson`,
`ntas.geojson`). Those files are produced into [`outputs/`](outputs/) by the
Python pipeline and are **not** committed (large generated artifacts).

**Working on layout or styling in Bolt:** import this repo from GitHub, then
either (a) set the preview root to `web/` and add tiny fixture files if needed,
or (b) run `py -3 -m nyc_housing.cli unified` locally and copy the generated
assets from `outputs/` next to `web/index.html` for a full map while you iterate.

The commute panel talks to `/api/routing-info` and `/api/commute-matrix` when you
use `py -3 -m nyc_housing.cli serve`; a plain static host falls back to approximate
commute estimates only.

### Publish to GitHub (for Bolt.new import)

This repo is initialized with `main` as the default branch. Push it once, then
in Bolt choose **Import from GitHub** and select this repository.

**Option A: GitHub CLI** (install from https://cli.github.com/, then):

```powershell
cd "path\to\NYC-Housing-Normalizer"
gh auth login
gh repo create NYC-Housing-Normalizer --public --source=. --remote=origin --push
```

Use another name if `NYC-Housing-Normalizer` is taken. Add `--private` if you want a private repo.

**Option B: GitHub website**

1. Create a new empty repository on GitHub (no README, no `.gitignore`).
2. Run:

```powershell
git remote add origin https://github.com/YOUR_USERNAME/YOUR_REPO.git
git push -u origin main
```

Use SSH (`git@github.com:...`) instead if you prefer.

## Quickstart

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
py -3 -m pip install -r requirements.txt
py -3 -m pip install -e .

py -3 -m nyc_housing.cli all                  # full city
py -3 -m nyc_housing.cli all --boroughs MN BK # faster: just two boroughs

# Serve the viewer with built-in commute routing on the same port:
py -3 -m nyc_housing.cli serve --port 8000
# Then open http://localhost:8000/index.html
```

If you only need static hosting and don't care about commute scoring, any
static server pointed at `outputs/` works (e.g. `py -3 -m http.server 8000
--directory outputs`). The viewer auto-detects the missing routing endpoint
and falls back to approximate commute estimates.

The first `all` will download a few hundred MB into `data/raw/` and parquet-cache
parsed tables in `data/processed/`. Re-runs are fast.

## Run with Docker

If you'd rather not manage a local Python env, the same pipeline + viewer runs
in containers. `data/` and `outputs/` are bind-mounted, so caches and generated
GeoJSON survive between runs.

```bash
docker compose build

# One-shot: download + model + export into ./outputs/.
docker compose --profile tools run --rm pipeline all --boroughs MN BK

# Long-running viewer with commute routing on http://localhost:8000
docker compose up -d routing

# Or static-only (no commute API) on http://localhost:8080
docker compose up -d web
```

The viewer fetches `properties.geojson` and friends over HTTP, so opening
`outputs/index.html` directly via `file://` will not work. Use the `routing`
service (recommended; serves the commute API too) or `web` (static only).

## Data sources

All open data, all linkable from the project plan. The URLs are pinned in
[`src/nyc_housing/config.py`](src/nyc_housing/config.py); update there if a
portal slug ever moves. No API key is needed for any of them. The map background
is [OpenStreetMap](https://www.openstreetmap.org/copyright), which needs no key either.

- **DOF rolling sales** (`usep-8jbt` on NYC Open Data): transaction price,
  date, BBL, building class.
- **PLUTO tabular** (`64uk-42ks`): lot attributes (year built, units, building
  area, lat/long centroid).
- **MTA GTFS subway**: `gtfs_subway.zip`; we use `shapes.txt`, `stops.txt`,
  `routes.txt`, `trips.txt`.
- **MTA subway entrances** (`i9wp-a4ja` on data.ny.gov): for nearest-subway
  walking-ish distance.
- **2020 NTAs** (`9nt8-h7nd`): neighborhood polygons for the zone picker.

## How the "deal score" works

For each sale, the pipeline fits a Ridge regression on `log(sale_price)` using:

| Feature | Why |
|---|---|
| `log_sqft` | Size is the dominant price driver. |
| `building_age` | Age effects net of any pre-war premium captured by class. |
| `pluto_num_floors` | Building scale. |
| `nearest_subway_m`, `subway_count_400m`, `subway_count_800m` | Transit access. |
| `borough_code` (one-hot) | Macro location. |
| `building_class_letter` | DOF class A/B/C/D/R… is a strong housing-type signal. |
| `sale_year_quarter` | Absorbs market-wide moves so residuals are *relative*. |

`residual = actual log price - predicted log price`. `exp(residual) - 1` is the
percent above/below the model's expectation. Coefficients are written out to
[`outputs/manifest.json`](outputs/manifest.json) so the formula is fully
inspectable.

## Live site

[`publish-map.yml`](.github/workflows/publish-map.yml) rebuilds the map from the latest
city data every month, and whenever the code changes, then publishes it to
GitHub Pages. The live site is static, so its commute times are estimates.

## Tests

```bash
python -m pip install pytest
python -m pytest tests
```

## Repo layout

```
src/nyc_housing/
  config.py            # paths, dataset URLs, thresholds
  ingest.py            # download + parquet-cached loaders
  features.py          # cleaning, BBL join, transit + NTA features
  model.py             # hedonic ridge with FE; residuals
  viz_export.py        # per-source GeoJSON + manifest writers
  unified_export.py    # merge dof_sale + listing_sale + listing_rent → unified.geojson
  rent_ingest.py       # CSV plug-in interface for user-supplied rents
  zillow_search.py     # NYC borough bboxes → Zillow Search URL generator
  apify_client.py      # Apify REST client with maxItems / maxCost caps
  apify_ingest.py      # Run scraper, cache JSONL + parquet, dedupe across runs
  pyzill_ingest.py     # Optional: alternate Zillow ingest path via pyzill
  listings.py          # Flatten Zillow records, add transit + NTA features
  listings_score.py    # Score sale listings vs the hedonic model; fit rent model
  rentcast.py          # Optional AVM / property-record enrichment (budgeted)
  cli.py               # `nyc-housing` CLI entrypoint
web/
  index.html, app.js, styles.css   # static Leaflet front end
outputs/                            # generated by `cli build`
```

## Unified consumer view

The viewer loads a single `outputs/unified.geojson` that fuses three feeds
into one map. Each feature carries a `record_type`:

- `dof_sale`: historical NYC DOF rolling sale (transparent hedonic model).
- `listing_sale`: Zillow for-sale listing scored against the same model.
- `listing_rent`: Zillow for-rent listing scored against a small
  `log(monthly_rent)` model fit on the listings themselves.

Filter what shows up via the **Show on map** checkboxes (Recent sales / For
sale now / For rent now), or the **Buying / Renting / Everything** presets.
The map toggles between an area heat (Overview) and individual pins
(Explore); Auto chooses by zoom. Build the unified file any time without
re-running the heavy pipeline:

```powershell
py -3 -m nyc_housing.cli unified
```

`build` and `apify-build` both call this step at the end, so a normal
end-to-end run already produces `unified.geojson` + `unified_manifest.json`.

## Live listings via Apify (Zillow Search Scraper)

The Apify path is opt-in and budget-capped. Every run is started with both
`maxItems` and `maxTotalChargeUsd` on the platform side, so a runaway zoom-in
can't accidentally burn through your quota.

```powershell
# One-time: copy the env template and drop in your tokens. .env is gitignored.
Copy-Item .env.example .env
# Edit .env to set APIFY_TOKEN=apify_api_...
$env:APIFY_TOKEN = (Get-Content .env | Where-Object {$_ -match '^APIFY_TOKEN='}) -replace '^APIFY_TOKEN=', ''

# Pull a small sample (Manhattan only, both rent + sale, capped at 500 items / $1):
py -3 -m nyc_housing.cli apify-download --boroughs MN --max-items 500 --max-cost 1

# Then enrich + score + write GeoJSON for the web UI:
py -3 -m nyc_housing.cli apify-build
```

Generated files (alongside the open-data outputs):

- `outputs/apify_sales.geojson`, `outputs/apify_rentals.geojson`
- `outputs/apify_manifest.json`: last run id, fetched-at, model stats
- `data/processed/apify_listings.parquet`: deduped union of all runs
- `data/raw/apify/<run_id>.jsonl`: verbatim scraper output for reproducibility

Inside Cursor you can use the **Apify MCP** (`user-apify`) interactively for
`fetch-actor-details` / `call-actor` exploration; the CLI and Docker path use
the same REST endpoints so production runs never depend on the IDE.

### Optional: pyzill (alternative to Apify)

If you'd rather not pay Apify, you can ingest Zillow via
[pyzill](https://github.com/johnbalvin/pyzill). The adapter writes the same
canonical parquet caches Apify uses, so `apify-build` and `unified` work
unchanged.

```powershell
py -3 -m pip install pyzill
# Optional but strongly recommended:
$env:PYZILL_PROXY_URL = "http://user:pass@your-residential-proxy:port"

py -3 -m nyc_housing.cli pyzill-download --boroughs MN BK --tile-cols 2 --tile-rows 2
py -3 -m nyc_housing.cli apify-build  # same downstream
```

Per pyzill's README each bbox query returns up to ~500 results; the adapter
tiles each borough and dedupes by zpid. Without a residential proxy Zillow
may block requests. This is a third-party scraping risk shared by any direct
client.

### Optional: RentCast enrichment

`nyc-housing rentcast-enrich --max-requests 50` consults RentCast for AVM
value/rent estimates and property records (year built, beds/baths) keyed by
lat/lon and address, writing `data/processed/rentcast_enriched.parquet`. The
request budget is a hard cap so a stuck loop can't drain your quota.

### Secrets (local + Docker)

| Var | Used by | Where to set |
|---|---|---|
| `APIFY_TOKEN` | `apify-download`, `apify-build` | shell env, or `.env` (auto-loaded by docker compose) |
| `RENTCAST_API_KEY` | `rentcast-enrich` | shell env, or `.env` |
| `GOOGLE_MAPS_API_KEY` | `serve` (commute routing) | shell env, or `.env` |
| `ROUTING_PROVIDER` | `serve` (commute routing) | shell env, or `.env`. `google_routes` or `straight_line` |

`.env.example` documents the shape; `.env` is gitignored. `docker-compose.yml`
reads `.env` via `env_file` and forwards both vars into the `pipeline` service.

## Real commute times (work anchor)

When you set a work address in the preferences wizard, listings are scored by
how long it actually takes to get there in **minutes**, not by haversine
distance. The browser sends batched origin coordinates to a small Python
proxy that calls a routing provider on the server side. Your API key never
reaches the client bundle.

Run the combined viewer + routing API in one process:

```powershell
py -3 -m nyc_housing.cli serve --port 8000
# Then open http://localhost:8000/index.html
```

The same command replaces the old `py -3 -m http.server` flow. It serves
`outputs/` (falling back to `web/` for source files that haven't been built
into the output yet) and exposes two API routes:

| Route | Purpose |
|---|---|
| `GET /api/routing-info` | Reports which provider is active, whether estimates are approximate, and which modes are supported. The viewer uses this to decide whether to disclaim its commute numbers. |
| `POST /api/commute-matrix` | Batched lookup: `{origins: [[lat,lon]...], destination: [lat,lon], mode: "transit"\|"driving", departure_iso?}` → `{minutes: [...], distance_m: [...], approximate, provider}` |

### Provider options

- **`google_routes` (recommended).** Uses Google Routes API
  `computeRouteMatrix` with traffic-aware driving and real transit
  schedules. Enable the *Routes API* on your GCP project and put the key in
  `.env` as `GOOGLE_MAPS_API_KEY`. Pricing: roughly $0.005 per origin-element
  for matrix calls; budget accordingly.
- **`straight_line` (default fallback).** No API key; uses haversine distance
  times a per-mode average speed (driving ~25 km/h, transit ~14 km/h with a
  baseline overhead). Marked **approximate** in the response so the UI shows
  a `~` prefix on all minute readouts.

The provider is chosen automatically: `google_routes` when
`GOOGLE_MAPS_API_KEY` is set, else `straight_line`. Force a choice with
`ROUTING_PROVIDER=straight_line` in `.env` to keep dev free even when a key
is configured.

### Cost controls and caching

- The viewer **grid-snaps** each listing to a ~220 m cell before asking for
  durations, so thousands of pins collapse to a few hundred unique origins
  per session.
- Results are persisted in `localStorage`, keyed by `(origin_cell,
  work_cell, mode, departure_bucket)`. A page refresh does not re-spend your
  quota.
- The proxy enforces a per-IP rate limit (30 requests / 10 s) and caps each
  call at 200 origins.
- A single map refresh asks for at most 600 new origins; the rest are filled
  in on subsequent refreshes as the user changes filters.

### Privacy

The proxy never logs origin coordinates or addresses. The only thing that
leaves your environment is the routing call to your chosen provider, made
with the server-side key. The viewer's address bar lookup still hits
OpenStreetMap's Nominatim geocoder (one request when you save the wizard),
which is unrelated to the routing path.

## Phase 2: rentals (pluggable ingest)

[`src/nyc_housing/rent_ingest.py`](src/nyc_housing/rent_ingest.py) defines a
small ABC `RentSource` and a CSV reference adapter. To plug in a feed:

1. Either drop a CSV at `data/raw/rents.csv` matching `RENT_SCHEMA` (the
   `csv` adapter picks it up), or subclass `RentSource` and call
   `register_rent_source(MyClass)`.
2. The same transit/NTA/residual machinery applies; the only modeling change
   is swapping the target from `log(sale_price)` to `log(monthly_rent)`.

Why this is Phase 2 and not Phase 1: open NYC data does not publish unit-level
asking rents at city scale. HUD FMRs, NYC RGB reports, and ACS give *aggregate*
medians at ZIP/PUMA, useful as context layers but not enough to score one unit
against another.

## Caveats (please read before drawing conclusions)

- **Selection / hidden quality.** The model can't see condition, view, noise,
  contract terms, or co-op rules. A "deal" residual is *relative to observable
  traits*, not a guarantee.
- **Sales ≠ interiors.** Open sales data often lacks true interior sqft,
  especially for condos. Where missing, we fall back to PLUTO building
  area / residential units; this is a rough proxy and is labeled honestly.
- **Temporal.** Year-quarter fixed effects absorb market-wide moves, but
  block-level neighborhood gentrification/decline within a quarter is
  partially baked into residuals.
- **Phase 1 is sales, not listings.** "Browse apartments in this zone" here
  means recent transactions. Listing-level rents/for-sale is Phase 2.
