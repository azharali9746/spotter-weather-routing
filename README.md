# Spotter Weather-Aware Truck Routing

A stateless, full-stack weather-aware truck routing app that compares up to 3 driving routes using live geocoding, routing, and hourly weather forecasts, scores every route segment against freight risk and load-weight escalation rules, and displays a 0–48 hour departure risk heatmap.

## Live Demo

- **Render Deployment**: `https://<your-service-name>.onrender.com` *(replace with your live Render URL)*

## Stack & Pipeline

1. **Geocoding (cached)** — Resolves origin and destination queries with an in-memory normalized query cache and layered fallbacks:
   1. [Photon](https://photon.komoot.io/) (`5s` timeout)
   2. [OpenStreetMap Nominatim](https://nominatim.openstreetmap.org/) (with custom `User-Agent`, `Content-Type` JSON guard, and `5s` timeout)
   3. [Open-Meteo Geocoding API](https://open-meteo.com/en/docs/geocoding-api) (`5s` timeout, with automatic city-name retry for `City, ST` queries)
   4. Built-in fallback coordinates for 12 major US freight hubs (`Chicago, IL`, `Dallas, TX`, `Houston, TX`, `Atlanta, GA`, `Los Angeles, CA`, `New York, NY`, `Denver, CO`, `Seattle, WA`, `Miami, FL`, `Phoenix, AZ`, `Memphis, TN`, `Kansas City, MO`)
2. **Routing** — [OSRM](https://router.project-osrm.org/) returns up to 3 alternative driving routes with full GeoJSON geometry.
3. **Checkpoint Sampling** — Routes are sampled along haversine cumulative distance with linear UTC ETAs:
   - `≤ 250 mi` → every **10 miles**
   - `251 – 1,000 mi` → every **25 miles**
   - `> 1,000 mi` → every **50 miles**
4. **Weather** — Primary fetch runs **client-side in the browser** via Open-Meteo CORS (chunks of 25 checkpoints, visitor's own IP, avoiding cloud-host rate limits) and submits raw hourly payloads to the backend via `weather_by_coord`. If the browser fetch fails or a direct API caller omits/partially supplies `weather_by_coord`, the backend falls back to:
   - **Open-Meteo** batched requests (chunks of **15** points, `0.5s` pause between chunks, 1 quick retry after `1.5s` on HTTP 429/5xx)
   - **US National Weather Service (`api.weather.gov`)** fallback for US coordinates when Open-Meteo returns 429/5xx (grid-cell URL reuse + wind/precip mapping)
   - Thread-safe in-memory TTL cache (`30 min`, rounded to 2 decimal places) shared across Open-Meteo and NWS responses
   - Units: `wind_speed_10m` (`mph`), `rain` (`mm/hr ÷ 25.4 → in/hr`), and `snowfall` (`cm/hr ÷ 2.54 → in/hr`) in UTC.
5. **Risk Engine (`backend/routing/risk.py`)** — Scores each segment and ranks routes.
6. **0–48h Departure Heatmap** — Reuses the fetched hourly forecasts to evaluate the best route across 49 hourly departure windows (`+0h` to `+48h`).
7. **Frontend** — React + Vite + MapLibre GL JS (**OpenFreeMap Positron** vector basemap, no API key required) + Lucide icons.

## Risk Tiers & Load Escalation

| Risk Level | Wind (mph) | Rain (in/hr) | Snow (in/hr) |
| --- | --- | --- | --- |
| **Low (0)** | `< 25` | `< 0.10` | `< 0.5` |
| **Moderate (1)** | `25 – 34` | `0.10 – 0.24` | `0.5 – 0.99` |
| **High (2)** | `35 – 44` | `0.25 – 0.49` | `1.0 – 1.99` |
| **Severe (3)** | `45 – 54` | `0.50 – 1.00` | `2.0 – 3.0` |
| **No Travel (4)** | `≥ 55` | `> 1.00` | `> 3.0` |

**Combined Hazard Rule**: Each segment takes the highest risk level across wind, rain, and snow.

**Wind Load Escalation** (escalate only, never downgrade):
- `45 – 54 mph` wind **and** load weight `> 30,000 lb` → **No Travel**
- `35 – 44 mph` wind **and** load weight `> 40,000 lb` → **Severe** (minimum)

**Route Ranking Priority**:
1. Disqualify routes with any **No Travel** miles (sorted last)
2. Fewest **Severe** miles
3. Fewest **High** miles
4. Lowest mile-weighted average risk
5. Shortest duration (hours)

## Project Structure

```text
spotter-weather-routing/
├── backend/
│   ├── config/          # Django settings, WSGI/ASGI, URLs (API + SPA fallback)
│   ├── routing/         # Pure-Python risk engine & unit tests
│   ├── routing_api/     # Stateless POST /api/analyze-routes/ view, services, tests
│   ├── manage.py
│   └── requirements.txt
├── frontend/
│   ├── src/             # React + Vite + MapLibre GL UI
│   ├── index.html
│   └── package.json
├── build.sh             # Single-service Render build script
└── render.yaml          # Render Blueprint configuration
```

## API

### `POST /api/route-checkpoints/`

Geocodes the endpoints, fetches OSRM routes, and returns deduplicated sampled checkpoint coordinates so the browser can fetch Open-Meteo forecasts directly from the visitor's IP before calling `/api/analyze-routes/`.

Request body:

```json
{
  "origin": "Chicago, IL",
  "destination": "Dallas, TX",
  "departure_time": "2026-12-19T18:00:00Z"
}
```

Returns `origin`, `destination`, `departure_time_utc`, `start_date`, `end_date`, and `coords` (`[{ "key": "41.88,-87.63", "lat": 41.8781, "lon": -87.6298 }, ...]`).

### `POST /api/analyze-routes/`

Request body:

```json
{
  "origin": "Chicago, IL",
  "destination": "Dallas, TX",
  "load_weight_lb": 42000,
  "departure_time": "2026-12-19T18:00:00Z",
  "weather_by_coord": {
    "41.88,-87.63": {
      "hourly": {
        "time": ["2026-12-19T18:00"],
        "wind_speed_10m": [15.0],
        "rain": [0.0],
        "snowfall": [0.0]
      }
    }
  }
}
```

- `load_weight_lb` (optional, finite number `≥ 0`, default `0`)
- `departure_time` (optional ISO-8601 string, default current UTC time)
- `weather_by_coord` (optional object mapping `"lat,lon"` keys rounded to 2 decimal places to raw Open-Meteo `{ "hourly": ... }` payloads or pre-parsed `{ "times", "wind_speed_mph", "rain_rate_in_hr", "snow_rate_in_hr" }` series). When complete, skips server-side weather calls; when omitted, incomplete, or malformed per entry, missing coordinates fall back cleanly to the backend Open-Meteo → US NWS pipeline.

Returns geocoded `origin`/`destination`, ranked `routes` (with GeoJSON LineString geometry, risk mileage breakdown, and per-checkpoint weather/ETA/risk), `recommended_route_id`, and the 49-entry `heatmap` array (`+0h` to `+48h`).

## Local Development

### Backend

```bash
pip install -r backend/requirements.txt
python backend/manage.py runserver 8000
```

### Frontend

```bash
npm ci --prefix frontend   # or: npm install --prefix frontend
npm --prefix frontend run dev
```

In development, the frontend defaults to `http://127.0.0.1:8000` (override with `VITE_API_BASE_URL` in `frontend/.env`). In production builds served by Django, it defaults to same-origin (`""`).

## Running Tests

```bash
# Django system check
python backend/manage.py check

# API & pipeline unit tests (mocked HTTP)
python backend/manage.py test routing_api

# Pure risk engine unit tests (from backend/)
cd backend && python -m unittest routing.tests
```

## Single-Service Render Deployment

This repository is configured as a single Render web service where **Django + Gunicorn + WhiteNoise** serve both `/api/` endpoints (`/api/route-checkpoints/`, `/api/analyze-routes/`) and the compiled React/Vite bundle (`frontend/dist`).

### Option A: Blueprint (`render.yaml`)

1. Push the repository to GitHub/GitLab.
2. In Render, choose **New → Blueprint** and select this repository.
3. Render automatically reads [render.yaml](render.yaml), runs `./build.sh`, and starts:
   ```bash
   gunicorn config.wsgi:application --chdir backend --bind 0.0.0.0:$PORT
   ```

### Option B: Manual Web Service

- **Runtime**: Python
- **Build Command**: `./build.sh`
- **Start Command**: `gunicorn config.wsgi:application --chdir backend --bind 0.0.0.0:$PORT`

### Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DJANGO_SECRET_KEY` | Recommended | Dev fallback | Django secret key (auto-generated in `render.yaml`). |
| `DJANGO_DEBUG` | No | `False` when `RENDER` is set, else `True` | Enables/disables Django debug mode. |
| `ALLOWED_HOSTS` | No | `localhost,127.0.0.1,.onrender.com` | Comma-separated allowed hosts (`RENDER_EXTERNAL_HOSTNAME` is appended automatically). |
| `CORS_ALLOWED_ORIGINS` | No | Allow all origins | Optional comma-separated list when serving frontend from a separate origin. |
| `VITE_API_BASE_URL` | No | `""` in prod, `http://127.0.0.1:8000` in dev | Override API base URL at frontend build time if hosted separately. |
| `PYTHON_VERSION` | No | `3.11.9` (in `render.yaml`) | Python runtime version on Render. |
| `NODE_VERSION` | No | `20` (in `render.yaml`) | Node.js runtime version for building `frontend/` on Render. |

> **Note**: In `backend/config/settings.py`, `WHITENOISE_ROOT` points to `frontend/dist` so WhiteNoise serves built Vite assets at `/assets/...`, while `config/urls.py` falls back all non-`/api/`, non-`/admin/`, non-`/static/` routes to `frontend/dist/index.html`.
