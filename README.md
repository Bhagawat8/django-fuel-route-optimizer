# Fuel Route Optimizer — Engineering Report & Documentation

[![CI](https://github.com/Bhagawat8/django-fuel-route-optimizer/actions/workflows/ci.yml/badge.svg)](https://github.com/Bhagawat8/django-fuel-route-optimizer/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)

A production-grade **Django 6.1 + Django REST Framework** backend service that computes optimal US driving routes, selects cost-minimized refueling stops along the route for a vehicle with a **500-mile maximum range** and **10 MPG** fuel economy (`50`-gallon tank), calculates total trip fuel spend, and returns both standards-compliant **GeoJSON** and an interactive **Leaflet** map preview.

> **Walkthrough & Live Demo:** [Watch the 5-Minute API & Code Demo](https://www.loom.com/share/51cc9cc05c644e97a7d6289582b0f1a2)

![Interactive Leaflet Route & Fuel Stop Preview](docs/screenshots/leaflet_preview.png)

![OpenAPI Swagger UI](docs/screenshots/swagger_ui.png)

---

## Table of Contents

1. [Executive Summary](#1-executive-summary)
2. [System Architecture](#2-system-architecture)
3. [Dataset Audit & Data Engineering](#3-dataset-audit--data-engineering)
4. [Routing & External Call Budget](#4-routing--external-call-budget)
5. [Spatial Corridor Filtering & Fuel Optimization Algorithm](#5-spatial-corridor-filtering--fuel-optimization-algorithm)
6. [Verified Live Benchmarks](#6-verified-live-benchmarks)
7. [API Reference](#7-api-reference)
8. [Project Structure](#8-project-structure)
9. [Local Setup & Usage](#9-local-setup--usage)
10. [Testing, Linting & API Demo Guide](#10-testing-linting--api-demo-guide)

---

## 1. Executive Summary

| Requirement ([objective.txt](objective.txt)) | Implemented Solution |
| --- | --- |
| US start and finish locations | Accepts `"City, ST"`, arbitrary addresses, `"lat, lng"` strings, or `{"lat", "lng"}` objects; strictly enforces US bounds (`400 non_us_location` otherwise). |
| Map of the route + optimal fuel stops | Returns RFC 7946 `map_geojson` (`LineString` + Start/Finish/Stop `Point` markers) **and** a Django-served interactive Leaflet map at `map_preview_url` (keyless Esri World Street Map + OpenTopoMap fallback). |
| 500-mile max range & 10 MPG | Modeled in `apps/optimizer/engine.py` (`50`-gallon tank) using an exact variable-fill lookahead algorithm. |
| Total money spent on fuel | Reports `on_route_fuel_cost_usd`, `starting_tank_cost_usd`, `total_fuel_cost_usd` (across all `distance / 10` gallons consumed), and `estimated_savings_usd`. |
| Attached fuel price CSV | All `8,151` rows ingested into `6,738` unique stations and `8,151` preserved price quotes; pre-geocoded offline (`98.81%` exact city-level). |
| Latest stable Django & fast response | Built on **Django 6.1.4** + **DRF 3.18.3**; cached routes respond in **`1.9–2.6 ms`** (`0` external calls), coast-to-coast uncached in `~1.44 s`. |
| Minimal routing API calls (`1` ideal, `2–3` max) | **1 OSRM call** per uncached route (`0` for station geocoding, `0` for standard US city resolution, `0` on cache hit). |

---

## 2. System Architecture

```mermaid
flowchart LR
    Client["Client / Postman / Swagger"] --> API["DRF API Layer (apps/api)"]
    API --> Geo["LocationResolver (apps/routing/geocoder.py)"]
    Geo -->|Local Hit: 0 ext calls| Places[("USPlace Index (6,770 places)")]
    Geo -->|Address Fallback: <=1 call| ExtGeo["Nominatim / Photon"]
    API --> Router["Routing Provider (apps/routing/providers.py)"]
    Router -->|Cache Miss: 1 call| OSRM["OSRM Public API (or ORS)"]
    Router -->|Cache Hit: 0 calls| Cache[("Django Cache")]
    API --> Spatial["NumPy Corridor Filter (apps/routing/geometry.py)"]
    Spatial --> MemIdx[("In-Memory StationArrays (6,626 US stations)")]
    Spatial --> Opt["Lookahead Fuel Optimizer (apps/optimizer/engine.py)"]
    Opt --> Output["JSON + GeoJSON + Leaflet Preview (/routes/preview/)"]
```

### Design Principles

- **Zero Live Station Geocoding**: Fuel stations never trigger geocoding calls at request time; all coordinates are pre-resolved offline and stored in SQLite/PostgreSQL.
- **Pure Domain Isolation**: The fuel optimization math (`apps/optimizer/engine.py`) has zero dependency on Django ORM or HTTP, enabling deterministic unit tests and sub-millisecond execution.
- **Adapter Pattern for Routing**: `RoutingProvider` protocol defaults to zero-key **OSRM** (`router.project-osrm.org`, fetching compressed `polyline` geometry over a persistent HTTP keep-alive pool) and supports **OpenRouteService** via `ROUTING_PROVIDER=ors` + `ORS_API_KEY`.
- **In-Memory Columnar Spatial Snapshot & Startup Warm-Up**: Station latitudes, longitudes, prices, and metadata are pre-warmed at server startup into contiguous `NumPy` arrays (`< 1 MB` RAM) via `apps/stations/services.py` so corridor filtering never hits the database per request.
- **Compact Map Payloads & GZip Compression**: Full-resolution OSRM vertices are used for milepost/corridor accuracy, then simplified via iterative Ramer–Douglas–Peucker (`apps/routing/geometry.py`) before building `map_geojson` (cutting cross-country payloads from `~900 KB` to `~25 KB`), served with Django `GZipMiddleware`.

---

## 3. Dataset Audit & Data Engineering

Inspecting [fuel_prices_us.csv](fuel_prices_us.csv) revealed four real-world data challenges addressed in `apps/stations`:

| Finding in Raw CSV | Engineering Solution |
| --- | --- |
| **No `latitude`/`longitude` columns** (highway-exit addresses such as `"I-44, EXIT 283 & US-69"`). | Built offline pipeline (`build_geocode_cache` + `load_fuel_stations`) backed by GeoNames postal/cities500 dumps + Photon fallback, shipped in [data/city_state_geocodes.json](data/city_state_geocodes.json). |
| **Duplicate `OPIS Truckstop ID`s with different prices** (`8,151` rows across `6,738` unique IDs; e.g., ID `105` has 6 quotes from `$3.269` to `$3.429`). | Raw CSV stays untouched. `FuelStation` stores 1 record per unique `OPIS Truckstop ID` (`retail_price = min`, plus `avg_retail_price`, `max_retail_price`, `quote_count`), while `FuelPriceQuote` preserves all `8,151` raw rows. |
| **Trailing whitespace & abbreviations in `City`** (e.g., `"New Castle                              "`). | `normalize_text()` collapses whitespace; `city_key_variants()` handles `St/Saint`, `Ft/Fort`, `Mt/Mount`, and `New York/New York City`. |
| **57 state/province codes** (`48` contiguous US states + `9` Canadian provinces: `AB, BC, MB, NB, NS, ON, QC, SK, YT`). | Every row is preserved and tagged `country="US"` (`6,626` stations) or `country="CA"` (`112` stations); US route planning queries only `country="US"`. |

### Geocoding Coverage Results

- Unique `(City, State)` pairs in CSV: **`3,898`**
- Precomputed city/town coordinates in `data/city_state_geocodes.json`: **`3,841 / 3,898`** (`98.54%`)
- Loaded `FuelStation` records: **`6,738`** (`6,658` exact city-geocoded = **`98.81%`**, `80` state-centroid fallback = `1.19%`)
- Loaded `FuelPriceQuote` records: **`8,151`** (`100%` of raw CSV preserved)
- Local `USPlace` gazetteer records: **`6,770`**

---

## 4. Routing & External Call Budget

| Step | Standard `"City, ST"` or `{lat, lng}` | Arbitrary Street Address | Repeated / Cached Route |
| --- | --- | --- | --- |
| Start & Finish Geocoding | `0` calls (`USPlace` / bounds check) | `1–2` calls (Nominatim `countrycodes=us`) | `0` calls (Django cache) |
| Driving Route Polyline | `1` call (OSRM `/route/v1/driving`) | `1` call (OSRM) | `0` calls (Django cache) |
| Fuel Station Geocoding | `0` calls (offline DB + NumPy cache) | `0` calls | `0` calls |
| **Total External Calls** | **`1` call** | **`2–3` calls** | **`0` calls** |

---

## 5. Spatial Corridor Filtering & Fuel Optimization Algorithm

### A. 3-Stage Vectorized Corridor Projection (`apps/routing/geometry.py`)

1. **Bounding-Box Prefilter**: Eliminates stations outside the route's `[min_lat, max_lat] × [min_lng, max_lng]` envelope plus corridor padding.
2. **Coarse Vertex Proximity Filter**: Computes equirectangular distances from bounding-box stations to `~450` evenly sampled route vertices in a single vectorized NumPy pass.
3. **Local-Window Exact Segment Projection**: Projects surviving candidates onto full-resolution route segments only around their matching coarse vertices (`±step`), yielding exact `distance_from_route_miles` and route `milepost_miles`.
4. **Automatic Sparse-Corridor Widening**: Starts at `15` miles off-route (configurable) and widens (`30 → 50 → 75` miles) automatically only if a rural gap exceeds vehicle range.

### B. Exact Variable-Fill Lookahead Optimizer (`apps/optimizer/engine.py`)

Given sorted stations along `[0, D]` with `max_range = 500` miles and `mpg = 10`:

1. **Short Trips (`D <= 500` mi)**: On a full starting tank, `0` en-route stops are needed (`on_route_fuel_cost_usd = $0.00`), and `total_fuel_cost_usd` prices the `D / 10` gallons consumed at the corridor average price.
2. **Cheaper Station Ahead Within `500` Miles**: At station `i`, scan ahead for the first station `j` with `price_j < price_i` and `mile_j - mile_i <= 500`. Buy **only enough fuel** to reach `j` (or `0` if already carrying enough), skipping suboptimal intermediate pumps.
3. **No Cheaper Station Ahead**:
   - If `finish` is within `500` miles, buy **only enough fuel** to reach `finish`.
   - Otherwise, station `i` is the cheapest in the next `500`-mile window: **fill to full (`500` miles)** and proceed to the cheapest reachable station ahead.
4. **Transparent Cost Accounting**:
   - `on_route_fuel_cost_usd`: Exact sum of `gallons_purchased × retail_price` across all en-route stops.
   - `starting_tank_cost_usd`: Net starting-tank fuel consumed (`total_gallons_consumed - gallons_purchased_on_route`), priced using origin-region stations (first `150` miles) when available.
   - `total_fuel_cost_usd`: `on_route_fuel_cost_usd + starting_tank_cost_usd` across all `total_distance_miles / 10` gallons consumed.
   - `estimated_savings_usd`: Difference between paying `corridor_avg_price_per_gallon` for the trip vs. the optimized plan.
   - `estimated_detour_miles`: Informational off-route round-trip excursion (`sum(2 × distance_from_route_miles)`) across selected stops.

---

## 6. Verified Live Benchmarks

Measured locally against `manage.py runserver` + live OSRM public API + all `6,738` ingested stations:

| Test Scenario | HTTP | Distance (mi) | Stops | Total Cost | Est. Savings | External Calls | JSON Size | Server Processing |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `Austin, TX → Chicago, IL` (Cold) | `200` | `1,159.85` | `5` | `$325.75` | `$41.35` | `1` | `14.5 KB` | `1,735 ms` |
| `Austin, TX → Chicago, IL` (Cached) | `200` | `1,159.85` | `5` | `$325.75` | `$41.35` | `0` | `14.5 KB` | `1.88 ms` |
| `New York, NY → Los Angeles, CA` (Cold) | `200` | `2,793.90` | `16` | `$846.28` | `$112.43` | `1` | `25.2 KB` | `1,442 ms` |
| `New York, NY → Los Angeles, CA` (Cached) | `200` | `2,793.90` | `16` | `$846.28` | `$112.43` | `0` | `25.2 KB` | `2.57 ms` |
| `Dallas, TX → Houston, TX` (`≤500` mi) | `200` | `239.97` | `0` | `$71.62` | `$0.00` | `1` | `3.6 KB` | `324 ms` |
| `London, UK → Austin, TX` (Non-US) | `400` | — | — | — | — | `0` | `< 1 KB` | `< 5 ms` |

---

## 7. API Reference

| Method & Path | Purpose |
| --- | --- |
| `POST /api/v1/routes/optimize/` | Compute optimal route, fuel stops, total fuel cost, GeoJSON map, and Leaflet preview URL. |
| `GET /api/v1/routes/optimize/?start=...&finish=...` | Query-parameter equivalent of `POST /api/v1/routes/optimize/`. |
| `GET /api/v1/routes/preview/<route_id>/` | Interactive Leaflet map HTML page visualizing the route, Start/Finish pins, and fuel stop popups. |
| `GET /api/v1/stations/` | Paginated station explorer with `?state=`, `?city=`, `?country=`, and `?search=` filters. |
| `GET /api/v1/health/` | Dataset readiness and routing provider health probe. |
| `GET /api/docs/` | Interactive Swagger UI (OpenAPI 3 via `drf-spectacular`). |
| `GET /api/redoc/` | ReDoc API documentation. |

### Request Body (`POST /api/v1/routes/optimize/`)

```json
{
  "start": "Austin, TX",
  "finish": "Chicago, IL"
}
```

Optional tuning parameters (all default to the project specification):

- `max_range_miles` (default `500.0`)
- `mpg` (default `10.0`)
- `corridor_radius_miles` (default `15.0`)
- `initial_fuel_miles` (default `max_range_miles`)

Coordinate inputs are also supported:

```json
{
  "start": {"lat": 30.2672, "lng": -97.7431},
  "finish": {"lat": 41.8781, "lng": -87.6298}
}
```

### Error Format

All domain and validation errors return structured JSON:

```json
{
  "error": {
    "code": "non_us_location",
    "message": "Location 'London, UK' appears to be outside the United States.",
    "details": {}
  }
}
```

Codes: `validation_error` (`400`), `location_resolution_error` (`400`), `non_us_location` (`400`), `unreachable_fuel_route` (`422`), `routing_provider_error` (`502`).

---

## 8. Project Structure

```text
django-fuel-route-optimizer/
├── .github/workflows/ci.yml        # Automated CI checks (Django check, OpenAPI, Ruff, Pytest)
├── config/                         # Django project settings, URLs, WSGI/ASGI
├── apps/
│   ├── stations/                   # Models, CSV ingestion, offline geocode builder, NumPy cache
│   │   └── management/commands/
│   │       ├── build_geocode_cache.py
│   │       └── load_fuel_stations.py
│   ├── routing/                    # US location resolver, OSRM/ORS providers, corridor projection
│   ├── optimizer/                  # Pure variable-fill lookahead fuel optimizer
│   └── api/                        # DRF views, serializers, exception handler, GeoJSON builder
├── data/
│   └── city_state_geocodes.json    # Precomputed offline coordinates for 3,841/3,898 CSV towns
├── templates/api/
│   └── route_preview.html          # Django-served interactive Leaflet map view
├── tests/                          # Unit & API integration test suite (pytest)
├── postman/
│   └── Fuel_Route_Optimizer.postman_collection.json
├── fuel_prices_us.csv
├── Dockerfile
├── .dockerignore
├── LICENSE
├── requirements.txt
├── pyproject.toml
└── .env.example
```

---

## 9. Local Setup & Usage

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment (optional; sensible defaults work out of the box)
copy .env.example .env

# 4. Run migrations & collect static files
python manage.py migrate
python manage.py collectstatic --noinput

# 5. Load CSV fuel stations + precomputed coordinates into the database
python manage.py load_fuel_stations

# 6. Start the API server
python manage.py runserver
```

> **Note**: `data/city_state_geocodes.json` is included in the repository so `load_fuel_stations` runs completely offline in `< 1 second`. To regenerate it from GeoNames + Photon, run `python manage.py build_geocode_cache`.

### Docker Quick Start

```powershell
docker build -t fuel-route-optimizer .
docker run --rm -p 8000:8000 fuel-route-optimizer
```

---

## 10. Testing, Linting & API Demo Guide

### Automated Tests & Linter

```powershell
python manage.py check
python manage.py spectacular --validate --fail-on-warn --file schema.yml
ruff check .    # Verifies lint & import formatting
pytest          # Runs 24 unit & integration tests (optimizer math, ETL, routing, caching, errors, API)
```

### Postman Demo Workflow (≤ 5 Minutes)

- **Recorded Demo Video**: [https://www.loom.com/share/51cc9cc05c644e97a7d6289582b0f1a2](https://www.loom.com/share/51cc9cc05c644e97a7d6289582b0f1a2)

1. Import [postman/Fuel_Route_Optimizer.postman_collection.json](postman/Fuel_Route_Optimizer.postman_collection.json) into Postman.
2. Run **1. Health Check** (`GET /api/v1/health/`) to show `6,738` stations ready.
3. Run **2. Optimize Route (`Austin, TX -> Chicago, IL`)**:
   - Inspect `route_summary`, `fuel_stops`, and `meta.external_api_calls` (`1` cold, `0` cached).
   - Switch to Postman's **Visualize** tab to show the interactive Leaflet map rendered directly inside Postman.
   - Optionally open `map_preview_url` in a browser for the full-screen route summary & popup view.
4. Run **3. Cross-Country (`New York, NY -> Los Angeles, CA`)** and **4. Short Route (`Dallas, TX -> Houston, TX`)** to demonstrate multi-stop vs. zero-stop behavior.
5. Briefly walk through `apps/stations`, `apps/routing`, `apps/optimizer/engine.py`, and `pytest` results.
