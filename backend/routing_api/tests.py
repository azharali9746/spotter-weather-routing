from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase
from rest_framework.test import APIClient

from .services import (
    NOMINATIM_URL,
    PHOTON_TIMEOUT_SECONDS,
    PHOTON_URL,
    USER_AGENT,
    ExternalServiceError,
    GeocodingError,
    choose_sampling_interval_miles,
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

    def test_both_geocoders_failing_raises_external_service_error(self):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            requests.ConnectionError("Connection refused"),
            requests.Timeout("Nominatim timed out"),
        ]

        with self.assertRaises(ExternalServiceError) as ctx:
            geocode_place("Chicago, IL", session=mock_session)
        self.assertEqual(ctx.exception.status_code, 504)


class WeatherBatchTests(TestCase):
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


class AnalyzeRoutesAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()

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

    @patch("routing_api.services._make_session")
    def test_full_pipeline_ranking_and_heatmap(self, mock_make_session):
        dep = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        hours = [(dep + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(60)]

        # Route 1: heavy wind (46 mph -> NO_TRAVEL with 40,000 lb load)
        # Route 2: calm wind (10 mph -> LOW)
        def fake_get(url, params=None, timeout=15):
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
                    is_route_1 = idx < 11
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
