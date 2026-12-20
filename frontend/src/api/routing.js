const DEFAULT_BASE_URL = import.meta.env.PROD ? '' : 'http://127.0.0.1:8000';
const RAW_BASE_URL =
  import.meta.env.VITE_API_BASE_URL !== undefined
    ? import.meta.env.VITE_API_BASE_URL
    : DEFAULT_BASE_URL;
export const API_BASE_URL = RAW_BASE_URL.replace(/\/+$/, '');

const OPEN_METEO_URL = 'https://api.open-meteo.com/v1/forecast';
const BROWSER_WEATHER_BATCH_SIZE = 25;
const BROWSER_WEATHER_CHUNK_PAUSE_MS = 150;
const BROWSER_WEATHER_TIMEOUT_MS = 10000;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function fetchJsonWithTimeout(url, options, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    return { response, data };
  } finally {
    clearTimeout(timer);
  }
}

async function fetchBrowserOpenMeteoWeather(coords, startDate, endDate) {
  if (!Array.isArray(coords) || coords.length === 0 || !startDate || !endDate) {
    return null;
  }

  const weatherByCoord = {};

  for (let offset = 0; offset < coords.length; offset += BROWSER_WEATHER_BATCH_SIZE) {
    if (offset > 0) {
      await sleep(BROWSER_WEATHER_CHUNK_PAUSE_MS);
    }

    const chunk = coords.slice(offset, offset + BROWSER_WEATHER_BATCH_SIZE);
    const params = new URLSearchParams({
      latitude: chunk.map((c) => Number(c.lat).toFixed(5)).join(','),
      longitude: chunk.map((c) => Number(c.lon).toFixed(5)).join(','),
      hourly: 'wind_speed_10m,rain,snowfall',
      wind_speed_unit: 'mph',
      timezone: 'UTC',
      start_date: startDate,
      end_date: endDate,
    });

    const { response, data } = await fetchJsonWithTimeout(
      `${OPEN_METEO_URL}?${params.toString()}`,
      { method: 'GET' },
      BROWSER_WEATHER_TIMEOUT_MS
    );

    if (!response.ok || !data) {
      throw new Error(`Open-Meteo returned HTTP ${response.status}.`);
    }

    const items = Array.isArray(data) ? data : [data];
    if (items.length !== chunk.length) {
      throw new Error(`Open-Meteo returned ${items.length} items for ${chunk.length} coords.`);
    }

    chunk.forEach((coord, idx) => {
      const hourly = items[idx]?.hourly;
      if (hourly && Array.isArray(hourly.time) && hourly.time.length > 0) {
        weatherByCoord[coord.key] = { hourly };
      }
    });
  }

  return Object.keys(weatherByCoord).length > 0 ? weatherByCoord : null;
}

export async function analyzeRoutes({ origin, destination, loadWeightLb, departureTime }) {
  const payload = {
    origin: origin.trim(),
    destination: destination.trim(),
    load_weight_lb: loadWeightLb === '' || loadWeightLb == null ? 0 : Number(loadWeightLb),
  };

  if (departureTime && departureTime.trim()) {
    const parsed = new Date(departureTime);
    if (!Number.isNaN(parsed.getTime())) {
      payload.departure_time = parsed.toISOString();
    } else {
      payload.departure_time = departureTime.trim();
    }
  }

  // Step 1 & 2: Get sampled checkpoints, then fetch Open-Meteo directly from the
  // visitor's browser IP (bypassing Render's shared-IP rate limit). Any browser
  // weather fetch failure gracefully falls back to the backend's own weather pipeline.
  try {
    const cpBody = {
      origin: payload.origin,
      destination: payload.destination,
    };
    if (payload.departure_time) {
      cpBody.departure_time = payload.departure_time;
    }

    const cpResp = await fetch(`${API_BASE_URL}/api/route-checkpoints/`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(cpBody),
    });

    let cpData = null;
    try {
      cpData = await cpResp.json();
    } catch {
      cpData = null;
    }

    if (!cpResp.ok) {
      // Surface validation/geocoding/routing errors immediately without a duplicate call.
      if (cpResp.status === 400 || cpResp.status === 404) {
        const message =
          (cpData && (cpData.error || cpData.detail)) ||
          `Request failed with status ${cpResp.status}.`;
        const apiError = new Error(message);
        apiError.isApiClientError = true;
        throw apiError;
      }
    } else if (cpData && Array.isArray(cpData.coords) && cpData.coords.length > 0) {
      if (cpData.departure_time_utc) {
        payload.departure_time = cpData.departure_time_utc;
      }
      try {
        const weatherByCoord = await fetchBrowserOpenMeteoWeather(
          cpData.coords,
          cpData.start_date,
          cpData.end_date
        );
        if (weatherByCoord) {
          payload.weather_by_coord = weatherByCoord;
        }
      } catch (weatherErr) {
        console.warn(
          'Browser Open-Meteo weather fetch failed; falling back to backend weather service.',
          weatherErr
        );
      }
    }
  } catch (err) {
    // Re-throw explicit 400/404 API errors; otherwise proceed to backend fallback.
    if (err && err.isApiClientError) {
      throw err;
    }
  }

  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/analyze-routes/`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    const target = API_BASE_URL || window.location.origin;
    throw new Error(
      `Unable to reach the routing backend at ${target}. Make sure the Django server is running.`
    );
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (!response.ok) {
    const message =
      (data && (data.error || data.detail)) ||
      `Request failed with status ${response.status}.`;
    throw new Error(message);
  }

  return data;
}
