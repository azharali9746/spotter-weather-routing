from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase
from rest_framework.test import APIClient

from .services import (
    GEOCODE_TIMEOUT_SECONDS,
    NOMINATIM_URL,
    NWS_POINTS_URL,
    OPEN_METEO_BATCH_SIZE,
    OPEN_METEO_CHUNK_PAUSE_SECONDS,
    OPEN_METEO_GEOCODING_URL,
    OPEN_METEO_RETRY_DELAYS,
    PHOTON_TIMEOUT_SECONDS,
    PHOTON_URL,
    USER_AGENT,
    ExternalServiceError,
    GeocodingError,
    choose_sampling_interval_miles,
    clear_geocode_cache,
    clear_weather_cache,
    fetch_weather_batch,
    geocode_place,
    sample_route_checkpoints,
)


def _mock_response(payload, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


class SamplingTests(TestCase):
    def test_tiered_sampling_intervals(self):
        self.assertEqual(choose_sampling_interval_miles(120), 10)
        self.assertEqual(choose_sampling_interval_miles(250), 10)
        self.assertEqual(choose_sampling_interval_miles(500), 25)
        self.assertEqual(choose_sampling_interval_miles(1000), 25)
        self.assertEqual(choose_sampling_interval_miles(1500), 50)

    def test_sample_route_checkpoints_and_etas(self):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        coords = [[-87.6298, 41.8781], [-89.6501, 39.7817]]
        spacing, cps = sample_route_checkpoints(
            coordinates=coords,
            total_distance_miles=200.0,
            total_duration_seconds=7200.0,  # 2 hours
            departure_utc=dep,
        )
        self.assertEqual(spacing, 10)
        self.assertEqual(cps[0]["mile_marker"], 0.0)
        self.assertEqual(cps[0]["eta_utc"], "2026-12-19T12:00:00Z")
        self.assertEqual(cps[-1]["mile_marker"], 200.0)
        self.assertEqual(cps[-1]["eta_utc"], "2026-12-19T14:00:00Z")
        # 0, 10, 20, ..., 200 => 21 checkpoints
        self.assertEqual(len(cps), 21)


class GeocodingTests(TestCase):
    def setUp(self):
        clear_geocode_cache()

    def test_photon_success_skips_nominatim(self):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_response(
            {
                "features": [
                    {
                        "geometry": {"coordinates": [-87.6298, 41.8781]},
                        "properties": {"name": "Chicago", "state": "Illinois", "country": "US"},
                    }
                ]
            }
        )

        result = geocode_place("Chicago, IL", session=mock_session)
        self.assertEqual(result["lat"], 41.8781)
        self.assertEqual(result["lon"], -87.6298)
        self.assertEqual(mock_session.get.call_count, 1)
        call = mock_session.get.call_args
        self.assertEqual(call.args[0], PHOTON_URL)
        self.assertEqual(call.kwargs["timeout"], PHOTON_TIMEOUT_SECONDS)

    def test_falls_back_to_nominatim_on_photon_connection_error(self):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            requests.ConnectionError("Connection refused"),
            _mock_response(
                [
                    {
                        "lat": "41.8755616",
                        "lon": "-87.6244212",
                        "display_name": "Chicago, Cook County, Illinois, United States",
                    }
                ]
            ),
        ]

        result = geocode_place("Chicago, IL", session=mock_session)
        self.assertEqual(result["query"], "Chicago, IL")
        self.assertEqual(result["name"], "Chicago, Cook County, Illinois, United States")
        self.assertEqual(result["lat"], 41.875562)
        self.assertEqual(result["lon"], -87.624421)
        self.assertEqual(mock_session.get.call_count, 2)

        nominatim_call = mock_session.get.call_args_list[1]
        self.assertEqual(nominatim_call.args[0], NOMINATIM_URL)
        self.assertEqual(
            nominatim_call.kwargs["params"],
            {"q": "Chicago, IL", "format": "json", "limit": 1},
        )
        self.assertEqual(nominatim_call.kwargs["headers"]["User-Agent"], USER_AGENT)

    def test_falls_back_to_nominatim_on_photon_timeout(self):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            requests.Timeout("timed out"),
            _mock_response([]),
        ]

        with self.assertRaises(GeocodingError):
            geocode_place("Nowhereville, ZZ", session=mock_session)
        self.assertEqual(mock_session.get.call_count, 2)

    def test_all_geocoders_failing_non_hub_raises_external_service_error(self):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            requests.ConnectionError("Connection refused"),
            requests.Timeout("Nominatim timed out"),
            requests.Timeout("Open-Meteo timed out"),
        ]

        with self.assertRaises(ExternalServiceError) as ctx:
            geocode_place("Fictionaltown, ZZ", session=mock_session)
        self.assertEqual(ctx.exception.status_code, 504)
        self.assertEqual(mock_session.get.call_count, 3)

    def test_geocode_cache_reuses_normalized_query(self):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_response(
            {
                "features": [
                    {
                        "geometry": {"coordinates": [-96.797, 32.7767]},
                        "properties": {"name": "Dallas", "state": "Texas", "country": "US"},
                    }
                ]
            }
        )

        first = geocode_place("Dallas, TX", session=mock_session)
        second = geocode_place("  dallas,   tx ", session=mock_session)
        self.assertEqual(mock_session.get.call_count, 1)
        self.assertEqual(first["lat"], second["lat"])
        self.assertEqual(first["lon"], second["lon"])
        self.assertEqual(second["query"], "dallas,   tx")

    def test_nominatim_html_falls_back_to_open_meteo_geocoding(self):
        html_resp = _mock_response({}, status_code=429)
        html_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        html_resp.text = "\n<html><body>Access blocked</body></html>"

        om_resp = _mock_response(
            {
                "results": [
                    {
                        "name": "Chicago",
                        "admin1": "Illinois",
                        "country": "United States",
                        "latitude": 41.85003,
                        "longitude": -87.65005,
                    }
                ]
            }
        )

        mock_session = MagicMock()
        mock_session.get.side_effect = [
            requests.ConnectionError("Connection refused"),
            html_resp,
            om_resp,
        ]

        with self.assertLogs("routing_api.services", level="WARNING") as cm:
            result = geocode_place("Chicago, IL", session=mock_session)

        self.assertEqual(result["name"], "Chicago, Illinois, United States")
        self.assertEqual(result["lat"], 41.85003)
        self.assertEqual(result["lon"], -87.65005)
        self.assertEqual(mock_session.get.call_count, 3)

        om_call = mock_session.get.call_args_list[2]
        self.assertEqual(om_call.args[0], OPEN_METEO_GEOCODING_URL)
        self.assertEqual(
            om_call.kwargs["params"],
            {"name": "Chicago, IL", "count": 1, "format": "json"},
        )
        self.assertEqual(om_call.kwargs["timeout"], GEOCODE_TIMEOUT_SECONDS)

        log_output = "\n".join(cm.output)
        self.assertIn("HTTP 429", log_output)
        self.assertIn("Access blocked", log_output)

    def test_freight_hub_fallback_when_all_geocoders_fail(self):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            requests.ConnectionError("Photon refused"),
            requests.ConnectionError("Nominatim failed"),
            requests.ConnectionError("Open-Meteo failed"),
        ]

        result = geocode_place("Chicago, IL", session=mock_session)
        self.assertEqual(result["lat"], 41.8781)
        self.assertEqual(result["lon"], -87.6298)
        self.assertEqual(result["name"], "Chicago, Illinois, United States")
        self.assertEqual(mock_session.get.call_count, 3)


class WeatherBatchTests(TestCase):
    def setUp(self):
        clear_weather_cache()

    def test_snowfall_and_rain_unit_conversion(self):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_response(
            {
                "hourly": {
                    "time": ["2026-12-19T12:00", "2026-12-19T13:00"],
                    "wind_speed_10m": [20.0, 46.0],
                    "rain": [25.4, 0.0],  # 1.0 in/hr, 0.0 in/hr
                    "snowfall": [2.54, 5.08],  # 1.0 in/hr, 2.0 in/hr
                }
            }
        )
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        series_list = fetch_weather_batch(
            coords=[(41.8781, -87.6298)],
            start_utc=dep,
            end_utc=dep + timedelta(hours=1),
            session=mock_session,
        )
        self.assertEqual(len(series_list), 1)
        s = series_list[0]
        self.assertAlmostEqual(s["wind_speed_mph"][0], 20.0, places=4)
        self.assertAlmostEqual(s["rain_rate_in_hr"][0], 1.0, places=4)
        self.assertAlmostEqual(s["snow_rate_in_hr"][0], 1.0, places=4)
        self.assertAlmostEqual(s["snow_rate_in_hr"][1], 2.0, places=4)

        # Ensure precipitation_unit=inch was NOT passed (avoid double-conversion).
        called_params = mock_session.get.call_args.kwargs["params"]
        self.assertEqual(called_params["wind_speed_unit"], "mph")
        self.assertNotIn("precipitation_unit", called_params)

    @patch("routing_api.services.time.sleep")
    def test_batch_chunks_at_15_with_pause(self, mock_sleep):
        self.assertEqual(OPEN_METEO_BATCH_SIZE, 15)
        coords = [(35.0 + i * 0.1, -90.0 - i * 0.1) for i in range(20)]
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)

        def fake_get(url, params=None, timeout=15):
            count = len(params["latitude"].split(","))
            return _mock_response(
                [
                    {
                        "hourly": {
                            "time": ["2026-12-19T12:00"],
                            "wind_speed_10m": [10.0],
                            "rain": [0.0],
                            "snowfall": [0.0],
                        }
                    }
                    for _ in range(count)
                ]
            )

        mock_session = MagicMock()
        mock_session.get.side_effect = fake_get

        result = fetch_weather_batch(coords, dep, dep + timedelta(hours=1), session=mock_session)
        self.assertEqual(len(result), 20)
        self.assertEqual(mock_session.get.call_count, 2)
        chunk_sizes = [
            len(call.kwargs["params"]["latitude"].split(","))
            for call in mock_session.get.call_args_list
        ]
        self.assertEqual(chunk_sizes, [15, 5])
        mock_sleep.assert_called_once_with(OPEN_METEO_CHUNK_PAUSE_SECONDS)

    @patch("routing_api.services.time.sleep")
    def test_retries_on_429_once_quickly(self, mock_sleep):
        self.assertEqual(OPEN_METEO_RETRY_DELAYS, (1.5,))
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            _mock_response({}, status_code=429),
            _mock_response(
                {
                    "hourly": {
                        "time": ["2026-12-19T12:00"],
                        "wind_speed_10m": [12.0],
                        "rain": [0.0],
                        "snowfall": [0.0],
                    }
                },
                status_code=200,
            ),
        ]

        result = fetch_weather_batch(
            [(40.0, -88.0)],
            dep,
            dep + timedelta(hours=1),
            session=mock_session,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["wind_speed_mph"][0], 12.0)
        self.assertEqual(mock_session.get.call_count, 2)
        self.assertEqual(
            [c.args[0] for c in mock_sleep.call_args_list],
            [1.5],
        )

    @patch("routing_api.services.time.sleep")
    def test_exhausted_429_retries_non_us_raises_external_service_error(self, mock_sleep):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_response({}, status_code=429)

        with self.assertRaises(ExternalServiceError) as ctx:
            # Non-US coordinate (London) cannot fall back to US NWS.
            fetch_weather_batch(
                [(51.5074, -0.1278)],
                dep,
                dep + timedelta(hours=1),
                session=mock_session,
            )
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(mock_session.get.call_count, 2)
        self.assertEqual(
            [c.args[0] for c in mock_sleep.call_args_list],
            list(OPEN_METEO_RETRY_DELAYS),
        )

    @patch("routing_api.services.time.sleep")
    def test_open_meteo_429_falls_back_to_nws_and_caches(self, mock_sleep):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        forecast_hourly_url = "https://api.weather.gov/gridpoints/LOT/75,72/forecast/hourly"

        def fake_get(url, params=None, headers=None, timeout=15):
            if "open-meteo.com" in url:
                return _mock_response({}, status_code=429)
            if url.startswith(NWS_POINTS_URL):
                self.assertEqual(headers["User-Agent"], USER_AGENT)
                return _mock_response(
                    {"properties": {"forecastHourly": forecast_hourly_url}}
                )
            if url == forecast_hourly_url:
                self.assertEqual(headers["User-Agent"], USER_AGENT)
                return _mock_response(
                    {
                        "properties": {
                            "periods": [
                                {
                                    "startTime": "2026-12-19T06:00:00-06:00",
                                    "windSpeed": "15 to 25 mph",
                                    "probabilityOfPrecipitation": {"value": 80},
                                    "shortForecast": "Heavy Rain",
                                },
                                {
                                    "startTime": "2026-12-19T07:00:00-06:00",
                                    "windSpeed": "10 mph",
                                    "probabilityOfPrecipitation": {"value": 60},
                                    "shortForecast": "Chance Snow",
                                },
                            ]
                        }
                    }
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_session = MagicMock()
        mock_session.get.side_effect = fake_get

        first = fetch_weather_batch(
            [(41.8781, -87.6298)],
            dep,
            dep + timedelta(hours=1),
            session=mock_session,
        )
        self.assertEqual(len(first), 1)
        series = first[0]
        self.assertEqual(series["times"][0], datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(series["times"][1], datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(series["wind_speed_mph"], [25.0, 10.0])
        self.assertGreaterEqual(series["rain_rate_in_hr"][0], 0.5)
        self.assertEqual(series["snow_rate_in_hr"][0], 0.0)
        self.assertEqual(series["rain_rate_in_hr"][1], 0.0)
        self.assertGreaterEqual(series["snow_rate_in_hr"][1], 0.5)

        # 2 Open-Meteo attempts (1 quick retry) + 1 NWS points + 1 NWS hourly = 4 calls.
        self.assertEqual(mock_session.get.call_count, 4)
        mock_sleep.assert_called_once_with(1.5)

        # Repeat analysis with same rounded (lat, lon) hits cache (0 extra requests).
        second = fetch_weather_batch(
            [(41.8762, -87.6261)],
            dep,
            dep + timedelta(hours=1),
            session=mock_session,
        )
        self.assertEqual(mock_session.get.call_count, 4)
        self.assertEqual(second[0]["wind_speed_mph"], [25.0, 10.0])

    @patch("routing_api.services.time.sleep")
    def test_nws_fallback_reuses_same_grid_forecast_url(self, mock_sleep):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        forecast_hourly_url = "https://api.weather.gov/gridpoints/LOT/75,72/forecast/hourly"
        hourly_calls = 0

        def fake_get(url, params=None, headers=None, timeout=15):
            nonlocal hourly_calls
            if "open-meteo.com" in url:
                return _mock_response({}, status_code=429)
            if url.startswith(NWS_POINTS_URL):
                return _mock_response(
                    {"properties": {"forecastHourly": forecast_hourly_url}}
                )
            if url == forecast_hourly_url:
                hourly_calls += 1
                return _mock_response(
                    {
                        "properties": {
                            "periods": [
                                {
                                    "startTime": "2026-12-19T12:00:00Z",
                                    "windSpeed": "8 mph",
                                    "probabilityOfPrecipitation": {"value": 0},
                                    "shortForecast": "Sunny",
                                }
                            ]
                        }
                    }
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_session = MagicMock()
        mock_session.get.side_effect = fake_get

        result = fetch_weather_batch(
            [(41.88, -87.63), (41.89, -87.64)],
            dep,
            dep + timedelta(hours=1),
            session=mock_session,
        )
        self.assertEqual(len(result), 2)
        self.assertEqual(hourly_calls, 1)
        self.assertEqual(result[0]["wind_speed_mph"], [8.0])
        self.assertEqual(result[1]["wind_speed_mph"], [8.0])

    def test_weather_cache_reuses_rounded_coordinates(self):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_response(
            {
                "hourly": {
                    "time": ["2026-12-19T12:00"],
                    "wind_speed_10m": [18.0],
                    "rain": [0.0],
                    "snowfall": [0.0],
                }
            }
        )

        first = fetch_weather_batch(
            [(41.8781, -87.6298)],
            dep,
            dep + timedelta(hours=1),
            session=mock_session,
        )
        # Rounds to the same 2 decimal places (41.88, -87.63) -> cache hit.
        second = fetch_weather_batch(
            [(41.8762, -87.6261)],
            dep,
            dep + timedelta(hours=1),
            session=mock_session,
        )
        self.assertEqual(mock_session.get.call_count, 1)
        self.assertEqual(first[0]["wind_speed_mph"], second[0]["wind_speed_mph"])


class AnalyzeRoutesAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        clear_geocode_cache()
        clear_weather_cache()

    def test_validation_errors(self):
        r1 = self.client.post("/api/analyze-routes/", {}, format="json")
        self.assertEqual(r1.status_code, 400)

        r2 = self.client.post(
            "/api/analyze-routes/",
            {"origin": "Chicago, IL", "destination": "Dallas, TX", "load_weight_lb": -10},
            format="json",
        )
        self.assertEqual(r2.status_code, 400)

        r3 = self.client.post(
            "/api/analyze-routes/",
            {"origin": "Chicago, IL", "destination": "Dallas, TX", "departure_time": "not-a-date"},
            format="json",
        )
        self.assertEqual(r3.status_code, 400)

        for bad_weight in ("nan", "inf", "-inf"):
            r_wt = self.client.post(
                "/api/analyze-routes/",
                {"origin": "Chicago, IL", "destination": "Dallas, TX", "load_weight_lb": bad_weight},
                format="json",
            )
            self.assertEqual(r_wt.status_code, 400)

    @patch("routing_api.services._make_session")
    def test_full_pipeline_ranking_and_heatmap(self, mock_make_session):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        hours = [(dep + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(60)]

        # Route 1: heavy wind (46 mph -> NO_TRAVEL with 40,000 lb load)
        # Route 2: calm wind (10 mph -> LOW)
        weather_cursor = 0

        def fake_get(url, params=None, timeout=15):
            nonlocal weather_cursor
            if "photon.komoot.io" in url:
                q = params["q"]
                if "Chicago" in q:
                    return _mock_response(
                        {
                            "features": [
                                {
                                    "geometry": {"coordinates": [-87.6298, 41.8781]},
                                    "properties": {"name": "Chicago", "state": "Illinois", "country": "US"},
                                }
                            ]
                        }
                    )
                return _mock_response(
                    {
                        "features": [
                            {
                                "geometry": {"coordinates": [-89.6501, 39.7817]},
                                "properties": {"name": "Springfield", "state": "Illinois", "country": "US"},
                            }
                        ]
                    }
                )
            if "project-osrm.org" in url:
                return _mock_response(
                    {
                        "code": "Ok",
                        "routes": [
                            {
                                "distance": 160934.4,  # 100 mi
                                "duration": 7200.0,  # 2 h
                                "legs": [{"summary": "I-55 Windy"}],
                                "geometry": {
                                    "coordinates": [[-87.6298, 41.8781], [-89.6501, 39.7817]]
                                },
                            },
                            {
                                "distance": 177027.84,  # 110 mi
                                "duration": 9000.0,  # 2.5 h
                                "legs": [{"summary": "I-57 Calm"}],
                                "geometry": {
                                    "coordinates": [[-87.6298, 41.8781], [-88.2434, 40.1164], [-89.6501, 39.7817]]
                                },
                            },
                        ],
                    }
                )
            if "open-meteo.com" in url:
                lats = params["latitude"].split(",")
                # First 11 checkpoints belong to route 1 (100mi @ 10mi interval); next 12 belong to route 2 (110mi @ 10mi interval)
                items = []
                for idx in range(len(lats)):
                    is_route_1 = (weather_cursor + idx) < 11
                    wind = 46.0 if is_route_1 else 10.0
                    items.append(
                        {
                            "hourly": {
                                "time": hours,
                                "wind_speed_10m": [wind] * len(hours),
                                "rain": [0.0] * len(hours),
                                "snowfall": [0.0] * len(hours),
                            }
                        }
                    )
                weather_cursor += len(lats)
                return _mock_response(items)
            raise AssertionError(f"Unexpected URL: {url}")

        mock_session = MagicMock()
        mock_session.get.side_effect = fake_get
        mock_make_session.return_value.__enter__.return_value = mock_session

        resp = self.client.post(
            "/api/analyze-routes/",
            {
                "origin": "Chicago, IL",
                "destination": "Springfield, IL",
                "load_weight_lb": 40000,
                "departure_time": "2026-12-19T12:00:00Z",
            },
            format="json",
            HTTP_ORIGIN="http://localhost:5173",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")

        data = resp.json()
        self.assertEqual(len(data["routes"]), 2)
        # Route 2 (calm) must rank above Route 1 (disqualified NO_TRAVEL due to 46 mph + 40,000 lb)
        self.assertEqual(data["routes"][0]["route_id"], "route-2")
        self.assertTrue(data["routes"][0]["is_recommended"])
        self.assertFalse(data["routes"][0]["disqualified"])

        self.assertEqual(data["routes"][1]["route_id"], "route-1")
        self.assertTrue(data["routes"][1]["disqualified"])
        self.assertFalse(data["routes"][1]["is_recommended"])
        self.assertEqual(data["routes"][1]["no_travel_miles"], 100.0)

        # 0..48h inclusive = 49 entries
        self.assertEqual(len(data["heatmap"]), 49)
        self.assertEqual(data["heatmap"][0]["offset_hour"], 0)
        self.assertEqual(data["heatmap"][48]["offset_hour"], 48)
        self.assertEqual(data["heatmap"][0]["best_route_id"], "route-2")

    @patch("routing_api.services._make_session")
    def test_route_checkpoints_and_prefetched_weather_skips_server_weather(self, mock_make_session):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        hours = [(dep + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(60)]
        weather_calls = 0

        def fake_get(url, params=None, headers=None, timeout=15):
            nonlocal weather_calls
            if "photon.komoot.io" in url:
                q = params["q"]
                if "Chicago" in q:
                    return _mock_response(
                        {
                            "features": [
                                {
                                    "geometry": {"coordinates": [-87.6298, 41.8781]},
                                    "properties": {"name": "Chicago", "state": "Illinois", "country": "US"},
                                }
                            ]
                        }
                    )
                return _mock_response(
                    {
                        "features": [
                            {
                                "geometry": {"coordinates": [-89.6501, 39.7817]},
                                "properties": {"name": "Springfield", "state": "Illinois", "country": "US"},
                            }
                        ]
                    }
                )
            if "project-osrm.org" in url:
                return _mock_response(
                    {
                        "code": "Ok",
                        "routes": [
                            {
                                "distance": 32186.88,  # 20 mi -> 3 checkpoints (0, 10, 20)
                                "duration": 1800.0,
                                "legs": [{"summary": "I-55"}],
                                "geometry": {
                                    "coordinates": [[-87.6298, 41.8781], [-89.6501, 39.7817]]
                                },
                            }
                        ],
                    }
                )
            if "open-meteo.com" in url or "api.weather.gov" in url:
                weather_calls += 1
                raise AssertionError(f"Server weather fetch should not be called: {url}")
            raise AssertionError(f"Unexpected URL: {url}")

        mock_session = MagicMock()
        mock_session.get.side_effect = fake_get
        mock_make_session.return_value.__enter__.return_value = mock_session

        # Step 1: fetch checkpoints
        cp_resp = self.client.post(
            "/api/route-checkpoints/",
            {
                "origin": "Chicago, IL",
                "destination": "Springfield, IL",
                "departure_time": "2026-12-19T12:00:00Z",
            },
            format="json",
        )
        self.assertEqual(cp_resp.status_code, 200)
        cp_data = cp_resp.json()
        self.assertEqual(len(cp_data["coords"]), 3)
        self.assertIn("start_date", cp_data)
        self.assertIn("end_date", cp_data)

        # Step 2: supply complete raw Open-Meteo weather_by_coord
        weather_by_coord = {
            c["key"]: {
                "hourly": {
                    "time": hours,
                    "wind_speed_10m": [15.0] * len(hours),
                    "rain": [0.0] * len(hours),
                    "snowfall": [0.0] * len(hours),
                }
            }
            for c in cp_data["coords"]
        }

        resp = self.client.post(
            "/api/analyze-routes/",
            {
                "origin": "Chicago, IL",
                "destination": "Springfield, IL",
                "load_weight_lb": 40000,
                "departure_time": cp_data["departure_time_utc"],
                "weather_by_coord": weather_by_coord,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(weather_calls, 0)
        data = resp.json()
        self.assertEqual(data["routes"][0]["max_risk_label"], "LOW")
        self.assertEqual(data["routes"][0]["checkpoints"][0]["wind_speed_mph"], 15.0)

    @patch("routing_api.services._make_session")
    def test_partial_weather_by_coord_fetches_only_missing_on_server(self, mock_make_session):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        hours = [(dep + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(60)]
        fetched_counts = []

        def fake_get(url, params=None, headers=None, timeout=15):
            if "photon.komoot.io" in url:
                q = params["q"]
                if "Chicago" in q:
                    return _mock_response(
                        {
                            "features": [
                                {
                                    "geometry": {"coordinates": [-87.6298, 41.8781]},
                                    "properties": {"name": "Chicago", "state": "Illinois", "country": "US"},
                                }
                            ]
                        }
                    )
                return _mock_response(
                    {
                        "features": [
                            {
                                "geometry": {"coordinates": [-89.6501, 39.7817]},
                                "properties": {"name": "Springfield", "state": "Illinois", "country": "US"},
                            }
                        ]
                    }
                )
            if "project-osrm.org" in url:
                return _mock_response(
                    {
                        "code": "Ok",
                        "routes": [
                            {
                                "distance": 32186.88,  # 20 mi -> 3 checkpoints (0, 10, 20)
                                "duration": 1800.0,
                                "legs": [{"summary": "I-55"}],
                                "geometry": {
                                    "coordinates": [[-87.6298, 41.8781], [-89.6501, 39.7817]]
                                },
                            }
                        ],
                    }
                )
            if "open-meteo.com" in url:
                count = len(params["latitude"].split(","))
                fetched_counts.append(count)
                items = [
                    {
                        "hourly": {
                            "time": hours,
                            "wind_speed_10m": [20.0] * len(hours),
                            "rain": [0.0] * len(hours),
                            "snowfall": [0.0] * len(hours),
                        }
                    }
                    for _ in range(count)
                ]
                return _mock_response(items if count > 1 else items[0])
            raise AssertionError(f"Unexpected URL: {url}")

        mock_session = MagicMock()
        mock_session.get.side_effect = fake_get
        mock_make_session.return_value.__enter__.return_value = mock_session

        # Provide only the first checkpoint (origin 41.88,-87.63).
        resp = self.client.post(
            "/api/analyze-routes/",
            {
                "origin": "Chicago, IL",
                "destination": "Springfield, IL",
                "load_weight_lb": 40000,
                "departure_time": "2026-12-19T12:00:00Z",
                "weather_by_coord": {
                    "41.88,-87.63": {
                        "hourly": {
                            "time": hours,
                            "wind_speed_10m": [12.0] * len(hours),
                            "rain": [0.0] * len(hours),
                            "snowfall": [0.0] * len(hours),
                        }
                    }
                },
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        # Only the 2 missing checkpoints were fetched server-side.
        self.assertEqual(fetched_counts, [2])
        cps = resp.json()["routes"][0]["checkpoints"]
        self.assertEqual(cps[0]["wind_speed_mph"], 12.0)
        self.assertEqual(cps[1]["wind_speed_mph"], 20.0)
        self.assertEqual(cps[2]["wind_speed_mph"], 20.0)

    @patch("routing_api.services._make_session")
    def test_malformed_prefetched_hourly_time_falls_back_cleanly(self, mock_make_session):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        hours = [(dep + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(60)]
        fetched_counts = []

        def fake_get(url, params=None, headers=None, timeout=15):
            if "photon.komoot.io" in url:
                q = params["q"]
                if "Chicago" in q:
                    return _mock_response(
                        {
                            "features": [
                                {
                                    "geometry": {"coordinates": [-87.6298, 41.8781]},
                                    "properties": {"name": "Chicago", "state": "Illinois", "country": "US"},
                                }
                            ]
                        }
                    )
                return _mock_response(
                    {
                        "features": [
                            {
                                "geometry": {"coordinates": [-89.6501, 39.7817]},
                                "properties": {"name": "Springfield", "state": "Illinois", "country": "US"},
                            }
                        ]
                    }
                )
            if "project-osrm.org" in url:
                return _mock_response(
                    {
                        "code": "Ok",
                        "routes": [
                            {
                                "distance": 32186.88,  # 20 mi -> 3 checkpoints
                                "duration": 1800.0,
                                "legs": [{"summary": "I-55"}],
                                "geometry": {
                                    "coordinates": [[-87.6298, 41.8781], [-89.6501, 39.7817]]
                                },
                            }
                        ],
                    }
                )
            if "open-meteo.com" in url:
                count = len(params["latitude"].split(","))
                fetched_counts.append(count)
                return _mock_response(
                    [
                        {
                            "hourly": {
                                "time": hours,
                                "wind_speed_10m": [14.0] * len(hours),
                                "rain": [0.0] * len(hours),
                                "snowfall": [0.0] * len(hours),
                            }
                        }
                        for _ in range(count)
                    ]
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_session = MagicMock()
        mock_session.get.side_effect = fake_get
        mock_make_session.return_value.__enter__.return_value = mock_session

        # One non-list time value and one invalid ISO string must trigger fallback, not 500.
        resp = self.client.post(
            "/api/analyze-routes/",
            {
                "origin": "Chicago, IL",
                "destination": "Springfield, IL",
                "load_weight_lb": 40000,
                "departure_time": "2026-12-19T12:00:00Z",
                "weather_by_coord": {
                    "41.88,-87.63": {"hourly": {"time": "bad"}},
                    "39.78,-89.65": {"hourly": {"time": ["not-a-date"]}},
                },
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(fetched_counts, [3])
        self.assertEqual(resp.json()["routes"][0]["checkpoints"][0]["wind_speed_mph"], 14.0)
