"""API views for weather-aware truck routing."""

import math

from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .services import (
    RoutingServiceError,
    analyze_routes,
    get_route_checkpoints,
    parse_departure_time,
)


@api_view(["POST"])
def route_checkpoints_view(request):
    """POST /api/route-checkpoints/ — geocode, route, and return unique checkpoint coordinates.

    Allows the browser to fetch Open-Meteo forecasts directly from the visitor's IP
    before submitting `weather_by_coord` to POST /api/analyze-routes/.
    """
    data = request.data if isinstance(request.data, dict) else {}

    origin = data.get("origin")
    destination = data.get("destination")

    if not isinstance(origin, str) or not origin.strip():
        return Response(
            {"error": "'origin' is required and must be a non-empty string."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not isinstance(destination, str) or not destination.strip():
        return Response(
            {"error": "'destination' is required and must be a non-empty string."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        departure_time_utc = parse_departure_time(data.get("departure_time"))
        result = get_route_checkpoints(
            origin_query=origin,
            destination_query=destination,
            departure_time_utc=departure_time_utc,
        )
    except RoutingServiceError as exc:
        return Response({"error": str(exc)}, status=exc.status_code)

    return Response(result, status=status.HTTP_200_OK)


@api_view(["POST"])
def analyze_routes_view(request):
    """Stateless POST /api/analyze-routes/ endpoint.

    Expected JSON body:
    {
        "origin": "Chicago, IL",
        "destination": "Dallas, TX",
        "load_weight_lb": 42000,                  // optional, default 0
        "departure_time": "2026-12-19T18:00:00Z", // optional ISO-8601, default now UTC
        "weather_by_coord": { ... }               // optional pre-fetched hourly weather map
    }
    """
    data = request.data if isinstance(request.data, dict) else {}

    origin = data.get("origin")
    destination = data.get("destination")

    if not isinstance(origin, str) or not origin.strip():
        return Response(
            {"error": "'origin' is required and must be a non-empty string."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not isinstance(destination, str) or not destination.strip():
        return Response(
            {"error": "'destination' is required and must be a non-empty string."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    raw_weight = data.get("load_weight_lb", 0.0)
    if raw_weight is None or raw_weight == "":
        load_weight_lb = 0.0
    else:
        try:
            load_weight_lb = float(raw_weight)
        except (TypeError, ValueError):
            return Response(
                {"error": "'load_weight_lb' must be a valid number."},
                status=status.HTTP_400_BAD_REQUEST,
            )

    if not math.isfinite(load_weight_lb) or load_weight_lb < 0:
        return Response(
            {"error": "'load_weight_lb' must be a finite number greater than or equal to 0."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    weather_by_coord = data.get("weather_by_coord")
    if weather_by_coord is not None and not isinstance(weather_by_coord, dict):
        return Response(
            {"error": "'weather_by_coord' must be an object mapping 'lat,lon' keys to hourly weather."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        departure_time_utc = parse_departure_time(data.get("departure_time"))
        result = analyze_routes(
            origin_query=origin,
            destination_query=destination,
            load_weight_lb=load_weight_lb,
            departure_time_utc=departure_time_utc,
            weather_by_coord=weather_by_coord,
        )
    except RoutingServiceError as exc:
        return Response({"error": str(exc)}, status=exc.status_code)

    return Response(result, status=status.HTTP_200_OK)
