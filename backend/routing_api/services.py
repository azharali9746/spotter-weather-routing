"""Stateless weather-aware truck routing service layer.

Pipeline:
1. Photon geocoding (with OpenStreetMap Nominatim fallback) for origin and destination.
2. OSRM routing (up to 3 alternative routes with full GeoJSON geometry).
3. Tiered checkpoint sampling (10 / 25 / 50-mile intervals) with UTC ETAs.
4. Batched Open-Meteo hourly weather fetching (wind mph, rain mm/25.4, snowfall cm/2.54).
5. Risk scoring and route ranking via backend/routing/risk.py.
6. 0-48 hour departure-time heatmap built from the already-fetched hourly forecasts.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests
from dateutil import parser as date_parser

from routing.risk import (
    RiskLevel,
    RouteMetrics,
    SegmentRisk,
    calculate_segment_risk,
    rank_routes,
)

PHOTON_URL = "https://photon.komoot.io/api/"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
OSRM_BASE_URL = "https://router.project-osrm.org/route/v1/driving"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
NWS_POINTS_URL = "https://api.weather.gov/points"

USER_AGENT = "SpotterWeatherRouting/1.0 (https://spotter-weather-routing.onrender.com)"
NWS_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/geo+json"}
PHOTON_TIMEOUT_SECONDS = 5
GEOCODE_TIMEOUT_SECONDS = 5
REQUEST_TIMEOUT_SECONDS = 15

logger = logging.getLogger(__name__)

METERS_TO_MILES = 0.000621371192
EARTH_RADIUS_MILES = 3958.7613
MM_TO_INCHES = 25.4
CM_TO_INCHES = 2.54

MAX_ROUTES = 3
OPEN_METEO_BATCH_SIZE = 15
OPEN_METEO_RETRY_DELAYS = (1.5,)
OPEN_METEO_CHUNK_PAUSE_SECONDS = 0.5
WEATHER_CACHE_TTL_SECONDS = 1800
WEATHER_CACHE_MAX_ENTRIES = 1000
GEOCODE_CACHE_MAX_ENTRIES = 1000
HEATMAP_MAX_OFFSET_HOURS = 48
OPEN_METEO_MAX_FORECAST_DAYS = 16

_WIND_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")

_US_FREIGHT_HUBS: Dict[str, Dict[str, Any]] = {
    "chicago, il": {"name": "Chicago, Illinois, United States", "lat": 41.8781, "lon": -87.6298},
    "dallas, tx": {"name": "Dallas, Texas, United States", "lat": 32.7767, "lon": -96.797},
    "houston, tx": {"name": "Houston, Texas, United States", "lat": 29.7604, "lon": -95.3698},
    "atlanta, ga": {"name": "Atlanta, Georgia, United States", "lat": 33.749, "lon": -84.388},
    "los angeles, ca": {"name": "Los Angeles, California, United States", "lat": 34.0522, "lon": -118.2437},
    "new york, ny": {"name": "New York, New York, United States", "lat": 40.7128, "lon": -74.006},
    "denver, co": {"name": "Denver, Colorado, United States", "lat": 39.7392, "lon": -104.9903},
    "seattle, wa": {"name": "Seattle, Washington, United States", "lat": 47.6062, "lon": -122.3321},
    "miami, fl": {"name": "Miami, Florida, United States", "lat": 25.7617, "lon": -80.1918},
    "phoenix, az": {"name": "Phoenix, Arizona, United States", "lat": 33.4484, "lon": -112.074},
    "memphis, tn": {"name": "Memphis, Tennessee, United States", "lat": 35.1495, "lon": -90.049},
    "kansas city, mo": {"name": "Kansas City, Missouri, United States", "lat": 39.0997, "lon": -94.5786},
}

_geocode_cache_lock = threading.Lock()
_geocode_cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()

_weather_cache_lock = threading.Lock()
_weather_cache: OrderedDict[Tuple[float, float, str, str], Tuple[float, Dict[str, Any]]] = OrderedDict()


class RoutingServiceError(Exception):
    """Base exception for routing pipeline errors mapped to HTTP responses."""

    status_code: int = 500

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class ValidationError(RoutingServiceError):
    status_code = 400


class GeocodingError(RoutingServiceError):
    status_code = 404


class RouteNotFoundError(RoutingServiceError):
    status_code = 404


class ExternalServiceError(RoutingServiceError):
    status_code = 502


def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    return session


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_departure_time(value: Optional[str]) -> datetime:
    """Parse an optional ISO-8601 departure timestamp into a UTC-aware datetime."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return datetime.now(timezone.utc).replace(second=0, microsecond=0)
    try:
        parsed = date_parser.isoparse(str(value).strip())
    except (ValueError, TypeError) as exc:
        raise ValidationError(
            "Invalid 'departure_time'. Expected an ISO-8601 timestamp string."
        ) from exc

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def clear_geocode_cache() -> None:
    """Clear the in-memory geocoding cache."""
    with _geocode_cache_lock:
        _geocode_cache.clear()


def _normalize_geocode_query(query: str) -> str:
    return " ".join(query.strip().lower().split())


def _get_cached_geocode(norm_key: str, query: str) -> Optional[Dict[str, Any]]:
    with _geocode_cache_lock:
        entry = _geocode_cache.get(norm_key)
        if entry is None:
            return None
        _geocode_cache.move_to_end(norm_key)
        return {**entry, "query": query}


def _set_cached_geocode(norm_key: str, result: Dict[str, Any]) -> None:
    with _geocode_cache_lock:
        _geocode_cache[norm_key] = dict(result)
        _geocode_cache.move_to_end(norm_key)
        while len(_geocode_cache) > GEOCODE_CACHE_MAX_ENTRIES:
            _geocode_cache.popitem(last=False)


def _lookup_freight_hub_fallback(norm_key: str, query: str) -> Optional[Dict[str, Any]]:
    """Match a normalized query against the built-in major US freight hubs."""
    hub = _US_FREIGHT_HUBS.get(norm_key)
    if hub is None:
        # Strip optional trailing country suffix (e.g., "chicago, il, usa").
        for suffix in (", united states", ", usa", ", us"):
            if norm_key.endswith(suffix):
                hub = _US_FREIGHT_HUBS.get(norm_key[: -len(suffix)].strip())
                if hub is not None:
                    break
    if hub is None:
        # Allow unambiguous city-only queries (e.g., "chicago").
        for hub_key, candidate in _US_FREIGHT_HUBS.items():
            if hub_key.split(",", 1)[0] == norm_key:
                hub = candidate
                break
    if hub is None:
        return None
    return {
        "query": query,
        "name": hub["name"],
        "lat": hub["lat"],
        "lon": hub["lon"],
    }


def _response_content_type(resp: Any) -> str:
    headers = getattr(resp, "headers", None)
    if isinstance(headers, Mapping):
        for k, v in headers.items():
            if str(k).lower() == "content-type":
                return str(v)
    return ""


def _response_snippet(resp: Any, limit: int = 200) -> str:
    text = getattr(resp, "text", "")
    if not isinstance(text, str):
        return ""
    return " ".join(text[:limit].split())


def _geocode_with_photon(query: str, http: requests.Session) -> Dict[str, Any]:
    resp = http.get(
        PHOTON_URL,
        params={"q": query, "limit": 1},
        timeout=PHOTON_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    payload = resp.json()

    features = payload.get("features") or []
    if not features:
        raise GeocodingError(f"Could not geocode location: '{query}'.")

    feature = features[0]
    coords = (feature.get("geometry") or {}).get("coordinates") or []
    if len(coords) < 2:
        raise GeocodingError(f"Invalid coordinates returned for location: '{query}'.")

    lon, lat = float(coords[0]), float(coords[1])
    props = feature.get("properties") or {}
    name_parts: List[str] = []
    for key in ("name", "city", "state", "country"):
        part = props.get(key)
        if part and part not in name_parts:
            name_parts.append(str(part))
    display_name = ", ".join(name_parts) if name_parts else query

    return {
        "query": query,
        "name": display_name,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
    }


def _geocode_with_nominatim(query: str, http: requests.Session) -> Dict[str, Any]:
    try:
        resp = http.get(
            NOMINATIM_URL,
            params={"q": query, "format": "json", "limit": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=GEOCODE_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
    except requests.Timeout as exc:
        raise ExternalServiceError(f"Geocoding request timed out for '{query}'.", 504) from exc
    except requests.RequestException as exc:
        raise ExternalServiceError(f"Nominatim geocoding error for '{query}': {exc}") from exc

    status_code = getattr(resp, "status_code", "unknown")
    content_type = _response_content_type(resp)
    if content_type and "json" not in content_type.lower():
        logger.warning(
            "Nominatim returned non-JSON response for '%s' (HTTP %s, Content-Type: %s): %s",
            query,
            status_code,
            content_type,
            _response_snippet(resp),
        )
        raise ExternalServiceError(
            f"Nominatim returned non-JSON response (HTTP {status_code}) for '{query}'."
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        logger.warning(
            "Nominatim returned invalid JSON for '%s' (HTTP %s): %s",
            query,
            status_code,
            _response_snippet(resp),
        )
        raise ExternalServiceError(
            f"Nominatim returned invalid JSON (HTTP {status_code}) for '{query}'."
        ) from exc

    if not isinstance(payload, list) or not payload:
        raise GeocodingError(f"Could not geocode location: '{query}'.")

    item = payload[0]
    try:
        lat = float(item["lat"])
        lon = float(item["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise GeocodingError(f"Invalid coordinates returned for location: '{query}'.") from exc

    display_name = str(item.get("display_name") or query)
    return {
        "query": query,
        "name": display_name,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
    }


def _geocode_with_open_meteo(query: str, http: requests.Session) -> Dict[str, Any]:
    """Geocode using Open-Meteo Geocoding API."""
    candidates = [query]
    if "," in query:
        city_only = query.split(",", 1)[0].strip()
        if city_only and city_only not in candidates:
            candidates.append(city_only)

    payload: Any = None
    for candidate in candidates:
        try:
            resp = http.get(
                OPEN_METEO_GEOCODING_URL,
                params={"name": candidate, "count": 1, "format": "json"},
                timeout=GEOCODE_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            payload = resp.json()
        except requests.Timeout as exc:
            raise ExternalServiceError(f"Geocoding request timed out for '{query}'.", 504) from exc
        except (requests.RequestException, ValueError) as exc:
            raise ExternalServiceError(f"Open-Meteo geocoding error for '{query}': {exc}") from exc

        results = payload.get("results") if isinstance(payload, dict) else None
        if results:
            item = results[0]
            try:
                lat = float(item["latitude"])
                lon = float(item["longitude"])
            except (KeyError, TypeError, ValueError) as exc:
                raise GeocodingError(
                    f"Invalid coordinates returned for location: '{query}'."
                ) from exc

            name_parts: List[str] = []
            for key in ("name", "admin1", "country"):
                part = item.get(key)
                if part and part not in name_parts:
                    name_parts.append(str(part))
            display_name = ", ".join(name_parts) if name_parts else query
            return {
                "query": query,
                "name": display_name,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
            }

    raise GeocodingError(f"Could not geocode location: '{query}'.")


def geocode_place(query: str, session: Optional[requests.Session] = None) -> Dict[str, Any]:
    """Geocode a place name using cache, Photon, Nominatim, Open-Meteo, and US hub fallback."""
    cleaned = (query or "").strip()
    if not cleaned:
        raise ValidationError("Location query cannot be empty.")

    norm_key = _normalize_geocode_query(cleaned)
    cached = _get_cached_geocode(norm_key, cleaned)
    if cached is not None:
        return cached

    http = session or _make_session()
    last_error: Optional[ExternalServiceError] = None

    # 1. Photon
    try:
        result = _geocode_with_photon(cleaned, http)
        _set_cached_geocode(norm_key, result)
        return result
    except (requests.RequestException, ValueError) as exc:
        logger.warning(
            "Photon geocoding failed for '%s' (%s); falling back to Nominatim.",
            cleaned,
            exc,
        )

    # 2. OSM Nominatim
    try:
        result = _geocode_with_nominatim(cleaned, http)
        _set_cached_geocode(norm_key, result)
        return result
    except ExternalServiceError as exc:
        last_error = exc
        logger.warning(
            "Nominatim geocoding failed for '%s' (%s); falling back to Open-Meteo Geocoding.",
            cleaned,
            exc,
        )

    # 3. Open-Meteo Geocoding API
    try:
        result = _geocode_with_open_meteo(cleaned, http)
        _set_cached_geocode(norm_key, result)
        return result
    except ExternalServiceError as exc:
        last_error = exc
        logger.warning(
            "Open-Meteo geocoding failed for '%s' (%s); checking built-in US hub fallback.",
            cleaned,
            exc,
        )

    # 4. Built-in major US freight hubs fallback (last resort when external geocoders fail)
    hub_fallback = _lookup_freight_hub_fallback(norm_key, cleaned)
    if hub_fallback is not None:
        logger.warning("Using built-in US freight hub coordinates for '%s'.", cleaned)
        return hub_fallback

    if last_error is not None:
        raise last_error
    raise GeocodingError(f"Could not geocode location: '{cleaned}'.")


def fetch_osrm_routes(
    origin: Dict[str, Any],
    destination: Dict[str, Any],
    max_routes: int = MAX_ROUTES,
    session: Optional[requests.Session] = None,
) -> List[Dict[str, Any]]:
    """Fetch up to `max_routes` driving routes from OSRM with GeoJSON geometry."""
    url = (
        f"{OSRM_BASE_URL}/"
        f"{origin['lon']},{origin['lat']};{destination['lon']},{destination['lat']}"
    )
    params = {
        "alternatives": str(max_routes),
        "overview": "full",
        "geometries": "geojson",
        "steps": "false",
    }

    http = session or _make_session()
    try:
        resp = http.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
        resp.raise_for_status()
        payload = resp.json()
    except requests.Timeout as exc:
        raise ExternalServiceError("OSRM routing request timed out.", 504) from exc
    except (requests.RequestException, ValueError) as exc:
        raise ExternalServiceError(f"OSRM routing service error: {exc}") from exc

    code = payload.get("code")
    if code != "Ok":
        raise RouteNotFoundError(
            f"OSRM could not find a route between '{origin['name']}' and "
            f"'{destination['name']}' (status: {code})."
        )

    raw_routes = (payload.get("routes") or [])[:max_routes]
    if not raw_routes:
        raise RouteNotFoundError(
            f"No driving routes found between '{origin['name']}' and '{destination['name']}'."
        )

    routes: List[Dict[str, Any]] = []
    for idx, route in enumerate(raw_routes, start=1):
        distance_meters = float(route.get("distance") or 0.0)
        duration_seconds = float(route.get("duration") or 0.0)
        legs = route.get("legs") or []
        summary = (legs[0].get("summary") if legs else "") or f"Route {idx}"
        coordinates = (route.get("geometry") or {}).get("coordinates") or []
        if len(coordinates) < 2:
            coordinates = [
                [origin["lon"], origin["lat"]],
                [destination["lon"], destination["lat"]],
            ]

        routes.append(
            {
                "route_id": f"route-{idx}",
                "summary": summary,
                "total_distance_miles": distance_meters * METERS_TO_MILES,
                "total_duration_seconds": duration_seconds,
                "total_duration_hours": duration_seconds / 3600.0,
                "coordinates": coordinates,
            }
        )

    return routes


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance between two lat/lon points in miles."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_MILES * c


def choose_sampling_interval_miles(total_distance_miles: float) -> int:
    """Select 10 / 25 / 50-mile checkpoint spacing based on total route length."""
    if total_distance_miles <= 250.0:
        return 10
    if total_distance_miles <= 1000.0:
        return 25
    return 50


def sample_route_checkpoints(
    coordinates: Sequence[Sequence[float]],
    total_distance_miles: float,
    total_duration_seconds: float,
    departure_utc: datetime,
    interval_miles: Optional[int] = None,
) -> Tuple[int, List[Dict[str, Any]]]:
    """Sample route coordinates at 10/25/50-mile intervals with UTC ETAs.

    Args:
        coordinates: Sequence of [lon, lat] points from OSRM GeoJSON geometry.
        total_distance_miles: Official OSRM total distance in miles.
        total_duration_seconds: Official OSRM total duration in seconds.
        departure_utc: Timezone-aware UTC departure datetime.
        interval_miles: Optional override for sampling spacing.

    Returns:
        Tuple of (sampling_interval_miles, list of checkpoint dicts).
    """
    spacing = interval_miles or choose_sampling_interval_miles(total_distance_miles)

    if len(coordinates) < 2 or total_distance_miles <= 0.0:
        lon, lat = (
            (float(coordinates[0][0]), float(coordinates[0][1]))
            if coordinates
            else (0.0, 0.0)
        )
        return spacing, [
            {
                "index": 0,
                "mile_marker": 0.0,
                "fraction": 0.0,
                "lat": round(lat, 5),
                "lon": round(lon, 5),
                "eta_utc": _format_utc(departure_utc),
                "eta_dt": departure_utc,
            }
        ]

    # Build cumulative haversine distances along the polyline.
    cum_miles: List[float] = [0.0]
    for i in range(1, len(coordinates)):
        prev_lon, prev_lat = float(coordinates[i - 1][0]), float(coordinates[i - 1][1])
        cur_lon, cur_lat = float(coordinates[i][0]), float(coordinates[i][1])
        seg = haversine_miles(prev_lat, prev_lon, cur_lat, cur_lon)
        cum_miles.append(cum_miles[-1] + seg)

    geom_total = cum_miles[-1]
    if geom_total <= 0.0:
        lon, lat = float(coordinates[0][0]), float(coordinates[0][1])
        return spacing, [
            {
                "index": 0,
                "mile_marker": 0.0,
                "fraction": 0.0,
                "lat": round(lat, 5),
                "lon": round(lon, 5),
                "eta_utc": _format_utc(departure_utc),
                "eta_dt": departure_utc,
            }
        ]

    # Generate target mile markers along official route distance.
    targets: List[float] = [0.0]
    current = float(spacing)
    while current < total_distance_miles:
        targets.append(current)
        current += spacing
    if total_distance_miles - targets[-1] >= 0.5:
        targets.append(total_distance_miles)
    else:
        targets[-1] = total_distance_miles

    checkpoints: List[Dict[str, Any]] = []
    seg_idx = 0
    last_seg_idx = len(coordinates) - 2

    for idx, mile in enumerate(targets):
        fraction = min(1.0, max(0.0, mile / total_distance_miles))
        target_geom_mile = fraction * geom_total

        while seg_idx < last_seg_idx and cum_miles[seg_idx + 1] < target_geom_mile:
            seg_idx += 1

        seg_start = cum_miles[seg_idx]
        seg_end = cum_miles[seg_idx + 1]
        seg_len = seg_end - seg_start
        t = (target_geom_mile - seg_start) / seg_len if seg_len > 0.0 else 0.0
        t = min(1.0, max(0.0, t))

        lon1, lat1 = float(coordinates[seg_idx][0]), float(coordinates[seg_idx][1])
        lon2, lat2 = float(coordinates[seg_idx + 1][0]), float(coordinates[seg_idx + 1][1])
        lat = lat1 + (lat2 - lat1) * t
        lon = lon1 + (lon2 - lon1) * t

        eta_dt = departure_utc + timedelta(seconds=total_duration_seconds * fraction)
        checkpoints.append(
            {
                "index": idx,
                "mile_marker": round(mile, 2),
                "fraction": fraction,
                "lat": round(lat, 5),
                "lon": round(lon, 5),
                "eta_utc": _format_utc(eta_dt),
                "eta_dt": eta_dt,
            }
        )

    return spacing, checkpoints


def _safe_float(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def clear_weather_cache() -> None:
    """Clear the in-memory Open-Meteo coordinate weather cache."""
    with _weather_cache_lock:
        _weather_cache.clear()


def _weather_cache_key(
    lat: float,
    lon: float,
    start_date_iso: str,
    end_date_iso: str,
) -> Tuple[float, float, str, str]:
    return (round(lat, 2), round(lon, 2), start_date_iso, end_date_iso)


def _get_cached_weather(key: Tuple[float, float, str, str]) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    with _weather_cache_lock:
        entry = _weather_cache.get(key)
        if entry is None:
            return None
        expires_at, series = entry
        if now >= expires_at:
            del _weather_cache[key]
            return None
        _weather_cache.move_to_end(key)
        return series


def _set_cached_weather(key: Tuple[float, float, str, str], series: Dict[str, Any]) -> None:
    expires_at = time.monotonic() + WEATHER_CACHE_TTL_SECONDS
    with _weather_cache_lock:
        _weather_cache[key] = (expires_at, series)
        _weather_cache.move_to_end(key)
        while len(_weather_cache) > WEATHER_CACHE_MAX_ENTRIES:
            _weather_cache.popitem(last=False)


def _parse_open_meteo_item(item: Dict[str, Any]) -> Dict[str, Any]:
    hourly = item.get("hourly") or {}
    raw_times = hourly.get("time") or []
    parsed_times: List[datetime] = []
    for ts in raw_times:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        parsed_times.append(dt.astimezone(timezone.utc))

    winds = [_safe_float(v) for v in (hourly.get("wind_speed_10m") or [])]
    rains_in_hr = [_safe_float(v) / MM_TO_INCHES for v in (hourly.get("rain") or [])]
    snows_in_hr = [_safe_float(v) / CM_TO_INCHES for v in (hourly.get("snowfall") or [])]

    return {
        "times": parsed_times,
        "wind_speed_mph": winds,
        "rain_rate_in_hr": rains_in_hr,
        "snow_rate_in_hr": snows_in_hr,
    }


def _request_open_meteo_chunk(
    http: requests.Session,
    params: Dict[str, str],
) -> Any:
    """Request one Open-Meteo chunk with exponential backoff on 429 and 5xx."""
    max_attempts = len(OPEN_METEO_RETRY_DELAYS) + 1
    for attempt in range(max_attempts):
        try:
            resp = http.get(OPEN_METEO_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            status_code = getattr(resp, "status_code", None)
            if isinstance(status_code, int) and (status_code == 429 or status_code >= 500):
                if attempt < len(OPEN_METEO_RETRY_DELAYS):
                    delay = OPEN_METEO_RETRY_DELAYS[attempt]
                    logger.warning(
                        "Open-Meteo returned HTTP %s (attempt %d/%d); retrying in %.1fs.",
                        status_code,
                        attempt + 1,
                        max_attempts,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise ExternalServiceError(
                    f"Open-Meteo weather service error: HTTP {status_code} after {max_attempts} attempts.",
                    status_code=429 if status_code == 429 else 502,
                )
            resp.raise_for_status()
            return resp.json()
        except requests.Timeout as exc:
            raise ExternalServiceError("Open-Meteo weather request timed out.", 504) from exc
        except requests.HTTPError as exc:
            resp_status = getattr(getattr(exc, "response", None), "status_code", None)
            if isinstance(resp_status, int) and (resp_status == 429 or resp_status >= 500):
                if attempt < len(OPEN_METEO_RETRY_DELAYS):
                    delay = OPEN_METEO_RETRY_DELAYS[attempt]
                    logger.warning(
                        "Open-Meteo returned HTTP %s (attempt %d/%d); retrying in %.1fs.",
                        resp_status,
                        attempt + 1,
                        max_attempts,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise ExternalServiceError(
                    f"Open-Meteo weather service error: HTTP {resp_status} after {max_attempts} attempts.",
                    status_code=429 if resp_status == 429 else 502,
                ) from exc
            raise ExternalServiceError(f"Open-Meteo weather service error: {exc}") from exc
        except (requests.RequestException, ValueError) as exc:
            raise ExternalServiceError(f"Open-Meteo weather service error: {exc}") from exc

    raise ExternalServiceError("Open-Meteo weather service error: retries exhausted.")


def _is_us_coordinate(lat: float, lon: float) -> bool:
    """Return True if (lat, lon) lies within approximate US NWS coverage bounds."""
    if 24.0 <= lat <= 49.6 and -125.0 <= lon <= -66.8:
        return True  # Contiguous US
    if 51.0 <= lat <= 71.5 and -179.9 <= lon <= -129.0:
        return True  # Alaska
    if 18.8 <= lat <= 22.3 and -160.3 <= lon <= -154.7:
        return True  # Hawaii
    if 17.5 <= lat <= 18.6 and -67.5 <= lon <= -64.5:
        return True  # Puerto Rico / USVI
    return False


def _parse_nws_wind_speed_mph(value: Any) -> float:
    """Parse NWS wind speed strings such as '15 mph' or '10 to 20 mph'."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    matches = _WIND_NUMBER_RE.findall(str(value))
    if not matches:
        return 0.0
    return max(float(m) for m in matches)


def _estimate_nws_precip_rates(
    short_forecast: str,
    pop_percent: float,
) -> Tuple[float, float]:
    """Estimate (rain_in_hr, snow_in_hr) from NWS shortForecast and PoP percentage."""
    text = (short_forecast or "").lower()
    pop = max(0.0, min(100.0, pop_percent))
    rain_rate = 0.0
    snow_rate = 0.0

    if "blizzard" in text or "heavy snow" in text:
        snow_rate = 2.5 if pop >= 60 else 1.5
    elif any(kw in text for kw in ("snow", "wintry", "sleet", "freezing")):
        if pop >= 70:
            snow_rate = 1.2
        elif pop >= 40:
            snow_rate = 0.6
        elif pop >= 20:
            snow_rate = 0.25
    elif "flurries" in text:
        snow_rate = 0.1

    if any(kw in text for kw in ("heavy rain", "thunderstorm")):
        if pop >= 70:
            rain_rate = 0.6
        elif pop >= 40:
            rain_rate = 0.35
        elif pop >= 20:
            rain_rate = 0.15
        else:
            rain_rate = 0.05
    elif "rain" in text or "shower" in text:
        if pop >= 70:
            rain_rate = 0.3
        elif pop >= 40:
            rain_rate = 0.15
        elif pop >= 20:
            rain_rate = 0.05
    elif "drizzle" in text and pop >= 40:
        rain_rate = 0.05

    return rain_rate, snow_rate


def _parse_nws_hourly_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an NWS forecastHourly GeoJSON payload into the standard series dict."""
    periods = (payload.get("properties") or {}).get("periods") or []
    entries: List[Tuple[datetime, float, float, float]] = []

    for period in periods:
        raw_start = period.get("startTime")
        if not raw_start:
            continue
        dt = date_parser.isoparse(str(raw_start))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)

        wind_mph = _parse_nws_wind_speed_mph(period.get("windSpeed"))
        pop_obj = period.get("probabilityOfPrecipitation") or {}
        pop_val = _safe_float(pop_obj.get("value")) if isinstance(pop_obj, dict) else 0.0
        rain_in_hr, snow_in_hr = _estimate_nws_precip_rates(
            period.get("shortForecast") or "",
            pop_val,
        )
        entries.append((dt, wind_mph, rain_in_hr, snow_in_hr))

    entries.sort(key=lambda row: row[0])
    return {
        "times": [row[0] for row in entries],
        "wind_speed_mph": [row[1] for row in entries],
        "rain_rate_in_hr": [row[2] for row in entries],
        "snow_rate_in_hr": [row[3] for row in entries],
    }


def _fetch_nws_weather_for_coord(
    http: requests.Session,
    lat: float,
    lon: float,
    hourly_cache: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Fetch hourly forecast from US NWS api.weather.gov for a single coordinate."""
    points_url = f"{NWS_POINTS_URL}/{lat:.4f},{lon:.4f}"
    try:
        points_resp = http.get(
            points_url,
            headers=NWS_HEADERS,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        points_resp.raise_for_status()
        points_payload = points_resp.json()
    except requests.Timeout as exc:
        raise ExternalServiceError("NWS weather points request timed out.", 504) from exc
    except (requests.RequestException, ValueError) as exc:
        raise ExternalServiceError(f"NWS weather service error for ({lat:.2f}, {lon:.2f}): {exc}") from exc

    forecast_hourly_url = (points_payload.get("properties") or {}).get("forecastHourly")
    if not forecast_hourly_url:
        raise ExternalServiceError(
            f"NWS points response missing forecastHourly URL for ({lat:.2f}, {lon:.2f})."
        )

    if forecast_hourly_url in hourly_cache:
        return hourly_cache[forecast_hourly_url]

    try:
        hourly_resp = http.get(
            forecast_hourly_url,
            headers=NWS_HEADERS,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        hourly_resp.raise_for_status()
        hourly_payload = hourly_resp.json()
    except requests.Timeout as exc:
        raise ExternalServiceError("NWS hourly forecast request timed out.", 504) from exc
    except (requests.RequestException, ValueError) as exc:
        raise ExternalServiceError(f"NWS hourly forecast error: {exc}") from exc

    series = _parse_nws_hourly_payload(hourly_payload)
    hourly_cache[forecast_hourly_url] = series
    return series


def fetch_weather_batch(
    coords: Sequence[Tuple[float, float]],
    start_utc: datetime,
    end_utc: datetime,
    session: Optional[requests.Session] = None,
) -> List[Dict[str, Any]]:
    """Fetch batched hourly weather from Open-Meteo, falling back to US NWS on 429/5xx.

    Uses an in-memory TTL cache keyed by rounded (lat, lon) to 2 decimal places
    and date range, chunks misses at 15 coordinates per request, pauses 0.5s
    between chunks, and retries HTTP 429 / 5xx responses once quickly before
    falling back to api.weather.gov for US coordinates.

    Requests `wind_speed_unit=mph` with default metric precipitation so:
    - wind_speed_10m is in mph
    - rain is in mm/hr (converted via / 25.4 to in/hr)
    - snowfall is in cm/hr (converted via / 2.54 to in/hr)
    """
    if not coords:
        return []

    now_utc = datetime.now(timezone.utc)
    max_allowed_date = now_utc.date() + timedelta(days=OPEN_METEO_MAX_FORECAST_DAYS - 1)
    start_date = min(start_utc.date(), max_allowed_date)
    end_date = min(max(end_utc.date(), start_date), max_allowed_date)
    start_date_iso = start_date.isoformat()
    end_date_iso = end_date.isoformat()

    results: List[Optional[Dict[str, Any]]] = [None] * len(coords)
    missing: List[Tuple[int, float, float, Tuple[float, float, str, str]]] = []

    for idx, (lat, lon) in enumerate(coords):
        key = _weather_cache_key(lat, lon, start_date_iso, end_date_iso)
        cached = _get_cached_weather(key)
        if cached is not None:
            results[idx] = cached
        else:
            missing.append((idx, lat, lon, key))

    if not missing:
        return [item for item in results if item is not None]

    http = session or _make_session()
    nws_hourly_cache: Dict[str, Dict[str, Any]] = {}
    open_meteo_error: Optional[ExternalServiceError] = None
    open_meteo_unavailable = False

    for chunk_idx, offset in enumerate(range(0, len(missing), OPEN_METEO_BATCH_SIZE)):
        chunk = missing[offset : offset + OPEN_METEO_BATCH_SIZE]

        if not open_meteo_unavailable:
            if chunk_idx > 0:
                time.sleep(OPEN_METEO_CHUNK_PAUSE_SECONDS)

            lat_param = ",".join(f"{lat:.5f}" for _, lat, _, _ in chunk)
            lon_param = ",".join(f"{lon:.5f}" for _, _, lon, _ in chunk)

            params = {
                "latitude": lat_param,
                "longitude": lon_param,
                "hourly": "wind_speed_10m,rain,snowfall",
                "wind_speed_unit": "mph",
                "timezone": "UTC",
                "start_date": start_date_iso,
                "end_date": end_date_iso,
            }

            try:
                payload = _request_open_meteo_chunk(http, params)
                items = payload if isinstance(payload, list) else [payload]
                if len(items) != len(chunk):
                    raise ExternalServiceError(
                        f"Open-Meteo returned {len(items)} locations for batch of {len(chunk)}."
                    )
                for (orig_idx, _, _, key), item in zip(chunk, items):
                    series = _parse_open_meteo_item(item)
                    _set_cached_weather(key, series)
                    results[orig_idx] = series
                continue
            except ExternalServiceError as exc:
                if not (exc.status_code == 429 or 500 <= exc.status_code < 600):
                    raise
                open_meteo_error = exc
                open_meteo_unavailable = True
                logger.warning(
                    "Open-Meteo unavailable (%s); falling back to US NWS API for remaining %d coordinate(s).",
                    exc,
                    len(missing) - offset,
                )

        # Fallback to US National Weather Service API for US coordinates.
        for orig_idx, lat, lon, key in chunk:
            if not _is_us_coordinate(lat, lon):
                if open_meteo_error is not None:
                    raise open_meteo_error
                raise ExternalServiceError(
                    f"Weather service unavailable for non-US coordinate ({lat:.2f}, {lon:.2f})."
                )
            series = _fetch_nws_weather_for_coord(http, lat, lon, nws_hourly_cache)
            _set_cached_weather(key, series)
            results[orig_idx] = series

    return [item for item in results if item is not None]


def lookup_weather_at_eta(series: Dict[str, Any], eta_utc: datetime) -> Tuple[float, float, float]:
    """Find the nearest hourly weather values for `eta_utc` from a checkpoint series."""
    times: List[datetime] = series.get("times") or []
    if not times:
        return 0.0, 0.0, 0.0

    # Hourly timestamps are evenly spaced at 1-hour increments in UTC.
    first_time = times[0]
    diff_hours = (eta_utc - first_time).total_seconds() / 3600.0
    idx = int(round(diff_hours))
    idx = max(0, min(len(times) - 1, idx))

    winds = series.get("wind_speed_mph") or []
    rains = series.get("rain_rate_in_hr") or []
    snows = series.get("snow_rate_in_hr") or []

    wind = winds[idx] if idx < len(winds) else 0.0
    rain = rains[idx] if idx < len(rains) else 0.0
    snow = snows[idx] if idx < len(snows) else 0.0
    return wind, rain, snow


def _score_route_at_departure(
    route: Dict[str, Any],
    checkpoints: List[Dict[str, Any]],
    weather_series: List[Dict[str, Any]],
    load_weight_lb: float,
    departure_utc: datetime,
) -> Tuple[RouteMetrics, List[Dict[str, Any]], Dict[str, float], RiskLevel]:
    """Score a route's checkpoints and segments for a given UTC departure time."""
    total_distance = route["total_distance_miles"]
    total_duration_seconds = route["total_duration_seconds"]

    evaluated_checkpoints: List[Dict[str, Any]] = []
    for cp, series in zip(checkpoints, weather_series):
        eta_dt = departure_utc + timedelta(seconds=total_duration_seconds * cp["fraction"])
        wind_mph, rain_in_hr, snow_in_hr = lookup_weather_at_eta(series, eta_dt)
        risk = calculate_segment_risk(
            wind_speed_mph=wind_mph,
            load_weight_lb=load_weight_lb,
            rain_rate_in_hr=rain_in_hr,
            snow_rate_in_hr=snow_in_hr,
        )
        evaluated_checkpoints.append(
            {
                "mile_marker": cp["mile_marker"],
                "lat": cp["lat"],
                "lon": cp["lon"],
                "eta_utc": _format_utc(eta_dt),
                "wind_speed_mph": round(wind_mph, 2),
                "rain_rate_in_hr": round(rain_in_hr, 4),
                "snow_rate_in_hr": round(snow_in_hr, 4),
                "risk_level": int(risk),
                "risk_label": risk.name,
            }
        )

    segments: List[SegmentRisk] = []
    breakdown = {
        "low_miles": 0.0,
        "moderate_miles": 0.0,
        "high_miles": 0.0,
        "severe_miles": 0.0,
        "no_travel_miles": 0.0,
    }

    if len(evaluated_checkpoints) == 1:
        cp0 = evaluated_checkpoints[0]
        r0 = RiskLevel(cp0["risk_level"])
        segments.append(
            SegmentRisk(
                distance_miles=total_distance,
                wind_speed_mph=cp0["wind_speed_mph"],
                rain_rate_in_hr=cp0["rain_rate_in_hr"],
                snow_rate_in_hr=cp0["snow_rate_in_hr"],
                risk_level=r0,
            )
        )
        breakdown[f"{r0.name.lower()}_miles"] += total_distance
    else:
        for i in range(len(evaluated_checkpoints) - 1):
            curr = evaluated_checkpoints[i]
            nxt = evaluated_checkpoints[i + 1]
            seg_dist = max(0.0, nxt["mile_marker"] - curr["mile_marker"])
            curr_risk = RiskLevel(curr["risk_level"])
            segments.append(
                SegmentRisk(
                    distance_miles=seg_dist,
                    wind_speed_mph=curr["wind_speed_mph"],
                    rain_rate_in_hr=curr["rain_rate_in_hr"],
                    snow_rate_in_hr=curr["snow_rate_in_hr"],
                    risk_level=curr_risk,
                )
            )
            breakdown[f"{curr_risk.name.lower()}_miles"] += seg_dist

    max_risk = (
        max((RiskLevel(cp["risk_level"]) for cp in evaluated_checkpoints), default=RiskLevel.LOW)
    )

    metrics = RouteMetrics(
        route_id=route["route_id"],
        total_duration_hours=route["total_duration_hours"],
        total_distance_miles=total_distance,
        segments=segments,
    )
    return metrics, evaluated_checkpoints, breakdown, max_risk


def build_departure_heatmap(
    route_bundles: List[Dict[str, Any]],
    load_weight_lb: float,
    base_departure_utc: datetime,
    hours_ahead: int = HEATMAP_MAX_OFFSET_HOURS,
) -> List[Dict[str, Any]]:
    """Build a 0..hours_ahead departure risk heatmap using fetched hourly weather."""
    heatmap: List[Dict[str, Any]] = []

    for offset_hour in range(0, hours_ahead + 1):
        candidate_departure = base_departure_utc + timedelta(hours=offset_hour)
        candidates: List[Tuple[RouteMetrics, Dict[str, float], RiskLevel]] = []

        for bundle in route_bundles:
            metrics, _, breakdown, max_risk = _score_route_at_departure(
                route=bundle["route"],
                checkpoints=bundle["checkpoints"],
                weather_series=bundle["weather_series"],
                load_weight_lb=load_weight_lb,
                departure_utc=candidate_departure,
            )
            candidates.append((metrics, breakdown, max_risk))

        ranked = rank_routes([c[0] for c in candidates])
        best_metrics = ranked[0]
        by_id = {c[0].route_id: (c[1], c[2]) for c in candidates}
        best_breakdown, best_max_risk = by_id[best_metrics.route_id]

        heatmap.append(
            {
                "offset_hour": offset_hour,
                "departure_time_utc": _format_utc(candidate_departure),
                "best_route_id": best_metrics.route_id,
                "max_risk_level": int(best_max_risk),
                "max_risk_label": best_max_risk.name,
                "weighted_avg_risk": round(best_metrics.weighted_avg_risk, 4),
                "no_travel_miles": round(best_breakdown["no_travel_miles"], 2),
                "severe_miles": round(best_breakdown["severe_miles"], 2),
                "high_miles": round(best_breakdown["high_miles"], 2),
                "moderate_miles": round(best_breakdown["moderate_miles"], 2),
                "low_miles": round(best_breakdown["low_miles"], 2),
                "disqualified": best_metrics.no_travel_miles > 0,
            }
        )

    return heatmap


def _coord_weather_key(lat: float, lon: float) -> str:
    """Stable 2-decimal-place coordinate key shared with the frontend."""
    r_lat = round(float(lat), 2)
    r_lon = round(float(lon), 2)
    if r_lat == 0.0:
        r_lat = 0.0
    if r_lon == 0.0:
        r_lon = 0.0
    return f"{r_lat:.2f},{r_lon:.2f}"


def _parse_prefetched_weather_item(item: Any) -> Optional[Dict[str, Any]]:
    """Parse a pre-fetched hourly weather item from raw Open-Meteo or parsed format."""
    if not isinstance(item, dict):
        return None

    if "hourly" in item and isinstance(item["hourly"], dict):
        if not isinstance(item["hourly"].get("time"), list):
            return None
        try:
            series = _parse_open_meteo_item(item)
        except (ValueError, TypeError):
            return None
        return series if series["times"] else None

    raw_times = item.get("times")
    if isinstance(raw_times, list) and raw_times:
        parsed_times: List[datetime] = []
        for ts in raw_times:
            try:
                dt = date_parser.isoparse(str(ts))
            except (ValueError, TypeError):
                return None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            parsed_times.append(dt.astimezone(timezone.utc))

        winds = [_safe_float(v) for v in (item.get("wind_speed_mph") or [])]
        rains = [_safe_float(v) for v in (item.get("rain_rate_in_hr") or [])]
        snows = [_safe_float(v) for v in (item.get("snow_rate_in_hr") or [])]
        return {
            "times": parsed_times,
            "wind_speed_mph": winds,
            "rain_rate_in_hr": rains,
            "snow_rate_in_hr": snows,
        }

    return None


def _compute_weather_date_window(
    start_utc: datetime,
    end_utc: datetime,
) -> Tuple[str, str]:
    now_utc = datetime.now(timezone.utc)
    max_allowed_date = now_utc.date() + timedelta(days=OPEN_METEO_MAX_FORECAST_DAYS - 1)
    start_date = min(start_utc.date(), max_allowed_date)
    end_date = min(max(end_utc.date(), start_date), max_allowed_date)
    return start_date.isoformat(), end_date.isoformat()


def get_route_checkpoints(
    origin_query: str,
    destination_query: str,
    departure_time_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Geocode endpoints, fetch OSRM routes, and return unique checkpoint coords for browser weather fetch."""
    base_departure = (
        departure_time_utc.astimezone(timezone.utc)
        if departure_time_utc is not None
        else datetime.now(timezone.utc).replace(second=0, microsecond=0)
    )

    with _make_session() as session:
        origin = geocode_place(origin_query, session=session)
        destination = geocode_place(destination_query, session=session)
        osrm_routes = fetch_osrm_routes(
            origin=origin,
            destination=destination,
            max_routes=MAX_ROUTES,
            session=session,
        )

    seen_keys = set()
    unique_coords: List[Dict[str, Any]] = []
    max_duration_seconds = 0.0

    for route in osrm_routes:
        _, checkpoints = sample_route_checkpoints(
            coordinates=route["coordinates"],
            total_distance_miles=route["total_distance_miles"],
            total_duration_seconds=route["total_duration_seconds"],
            departure_utc=base_departure,
        )
        max_duration_seconds = max(max_duration_seconds, route["total_duration_seconds"])
        for cp in checkpoints:
            key = _coord_weather_key(cp["lat"], cp["lon"])
            if key not in seen_keys:
                seen_keys.add(key)
                unique_coords.append(
                    {
                        "key": key,
                        "lat": cp["lat"],
                        "lon": cp["lon"],
                    }
                )

    weather_end_utc = base_departure + timedelta(
        hours=HEATMAP_MAX_OFFSET_HOURS,
        seconds=max_duration_seconds,
    )
    start_date_iso, end_date_iso = _compute_weather_date_window(base_departure, weather_end_utc)

    return {
        "origin": origin,
        "destination": destination,
        "departure_time_utc": _format_utc(base_departure),
        "start_date": start_date_iso,
        "end_date": end_date_iso,
        "coords": unique_coords,
    }


def analyze_routes(
    origin_query: str,
    destination_query: str,
    load_weight_lb: float = 0.0,
    departure_time_utc: Optional[datetime] = None,
    weather_by_coord: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run the full stateless weather-aware routing analysis pipeline."""
    if load_weight_lb < 0:
        raise ValidationError("'load_weight_lb' must be greater than or equal to 0.")

    base_departure = (
        departure_time_utc.astimezone(timezone.utc)
        if departure_time_utc is not None
        else datetime.now(timezone.utc).replace(second=0, microsecond=0)
    )

    with _make_session() as session:
        origin = geocode_place(origin_query, session=session)
        destination = geocode_place(destination_query, session=session)
        osrm_routes = fetch_osrm_routes(
            origin=origin,
            destination=destination,
            max_routes=MAX_ROUTES,
            session=session,
        )

        # Sample checkpoints across all routes and flatten coordinates for batched fetching.
        route_entries: List[Dict[str, Any]] = []
        flat_coords: List[Tuple[float, float]] = []
        max_duration_seconds = 0.0

        for route in osrm_routes:
            spacing, checkpoints = sample_route_checkpoints(
                coordinates=route["coordinates"],
                total_distance_miles=route["total_distance_miles"],
                total_duration_seconds=route["total_duration_seconds"],
                departure_utc=base_departure,
            )
            start_idx = len(flat_coords)
            flat_coords.extend((cp["lat"], cp["lon"]) for cp in checkpoints)
            end_idx = len(flat_coords)
            max_duration_seconds = max(max_duration_seconds, route["total_duration_seconds"])
            route_entries.append(
                {
                    "route": route,
                    "sampling_interval_miles": spacing,
                    "checkpoints": checkpoints,
                    "weather_slice": (start_idx, end_idx),
                }
            )

        # Fetch enough hourly forecast coverage for departure ETAs AND the 0-48h heatmap.
        weather_end_utc = base_departure + timedelta(
            hours=HEATMAP_MAX_OFFSET_HOURS,
            seconds=max_duration_seconds,
        )
        start_date_iso, end_date_iso = _compute_weather_date_window(base_departure, weather_end_utc)

        all_weather_series: List[Optional[Dict[str, Any]]] = [None] * len(flat_coords)
        missing_indices: List[int] = []
        missing_coords: List[Tuple[float, float]] = []

        if isinstance(weather_by_coord, dict) and weather_by_coord:
            for idx, (lat, lon) in enumerate(flat_coords):
                key = _coord_weather_key(lat, lon)
                parsed = _parse_prefetched_weather_item(weather_by_coord.get(key))
                if parsed is not None:
                    all_weather_series[idx] = parsed
                    _set_cached_weather(
                        _weather_cache_key(lat, lon, start_date_iso, end_date_iso),
                        parsed,
                    )
                else:
                    missing_indices.append(idx)
                    missing_coords.append((lat, lon))
        else:
            missing_indices = list(range(len(flat_coords)))
            missing_coords = list(flat_coords)

        if missing_coords:
            if isinstance(weather_by_coord, dict) and weather_by_coord:
                logger.warning(
                    "Pre-fetched weather_by_coord missing %d/%d coordinates; fetching missing on server.",
                    len(missing_coords),
                    len(flat_coords),
                )
            fetched_series = fetch_weather_batch(
                coords=missing_coords,
                start_utc=base_departure,
                end_utc=weather_end_utc,
                session=session,
            )
            for idx, series in zip(missing_indices, fetched_series):
                all_weather_series[idx] = series

    # Slice weather series back per route and score at requested departure time.
    route_bundles: List[Dict[str, Any]] = []
    scored_by_id: Dict[str, Dict[str, Any]] = {}
    metrics_list: List[RouteMetrics] = []

    for entry in route_entries:
        start_idx, end_idx = entry["weather_slice"]
        weather_series = all_weather_series[start_idx:end_idx]
        route = entry["route"]
        checkpoints = entry["checkpoints"]

        metrics, evaluated_checkpoints, breakdown, max_risk = _score_route_at_departure(
            route=route,
            checkpoints=checkpoints,
            weather_series=weather_series,
            load_weight_lb=load_weight_lb,
            departure_utc=base_departure,
        )

        metrics_list.append(metrics)
        scored_by_id[metrics.route_id] = {
            "route_id": route["route_id"],
            "summary": route["summary"],
            "total_distance_miles": round(route["total_distance_miles"], 2),
            "total_duration_hours": round(route["total_duration_hours"], 2),
            "sampling_interval_miles": entry["sampling_interval_miles"],
            "no_travel_miles": round(breakdown["no_travel_miles"], 2),
            "severe_miles": round(breakdown["severe_miles"], 2),
            "high_miles": round(breakdown["high_miles"], 2),
            "moderate_miles": round(breakdown["moderate_miles"], 2),
            "low_miles": round(breakdown["low_miles"], 2),
            "weighted_avg_risk": round(metrics.weighted_avg_risk, 4),
            "max_risk_level": int(max_risk),
            "max_risk_label": max_risk.name,
            "disqualified": metrics.no_travel_miles > 0,
            "geometry": {
                "type": "LineString",
                "coordinates": route["coordinates"],
            },
            "checkpoints": evaluated_checkpoints,
        }
        route_bundles.append(
            {
                "route": route,
                "checkpoints": checkpoints,
                "weather_series": weather_series,
            }
        )

    ranked_metrics = rank_routes(metrics_list)
    ranked_routes: List[Dict[str, Any]] = []
    for rank_idx, m in enumerate(ranked_metrics, start=1):
        route_payload = scored_by_id[m.route_id]
        route_payload["rank"] = rank_idx
        route_payload["is_recommended"] = rank_idx == 1 and not route_payload["disqualified"]
        ranked_routes.append(route_payload)

    heatmap = build_departure_heatmap(
        route_bundles=route_bundles,
        load_weight_lb=load_weight_lb,
        base_departure_utc=base_departure,
        hours_ahead=HEATMAP_MAX_OFFSET_HOURS,
    )

    return {
        "origin": origin,
        "destination": destination,
        "load_weight_lb": round(load_weight_lb, 2),
        "departure_time_utc": _format_utc(base_departure),
        "recommended_route_id": (
            ranked_routes[0]["route_id"]
            if ranked_routes and ranked_routes[0]["is_recommended"]
            else None
        ),
        "routes": ranked_routes,
        "heatmap": heatmap,
    }
