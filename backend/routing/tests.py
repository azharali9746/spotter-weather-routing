import unittest
from .risk import calculate_segment_risk, RiskLevel, RouteMetrics, SegmentRisk, rank_routes

class TestRiskLogic(unittest.TestCase):
    def test_wind_thresholds(self):
        # >= 55 -> No Travel
        self.assertEqual(calculate_segment_risk(55, 10000), RiskLevel.NO_TRAVEL)
        # 45-54 mph + >30,000 lb -> No Travel
        self.assertEqual(calculate_segment_risk(45, 30001), RiskLevel.NO_TRAVEL)
        # 45-54 mph + <=30,000 lb -> Severe
        self.assertEqual(calculate_segment_risk(45, 30000), RiskLevel.SEVERE)
        # 35-44 mph + >40,000 lb -> Severe
        self.assertEqual(calculate_segment_risk(35, 40001), RiskLevel.SEVERE)
        # 35-44 mph + <=40,000 lb -> High
        self.assertEqual(calculate_segment_risk(35, 40000), RiskLevel.HIGH)

    def test_rain_thresholds(self):
        # Low <0.10 | Moderate 0.10–0.25 | High 0.25–0.50 | Severe 0.50–1.00 | No Travel >1.00
        self.assertEqual(calculate_segment_risk(0, 0, rain_rate_in_hr=0.05), RiskLevel.LOW)
        self.assertEqual(calculate_segment_risk(0, 0, rain_rate_in_hr=0.15), RiskLevel.MODERATE)
        self.assertEqual(calculate_segment_risk(0, 0, rain_rate_in_hr=0.30), RiskLevel.HIGH)
        self.assertEqual(calculate_segment_risk(0, 0, rain_rate_in_hr=0.75), RiskLevel.SEVERE)
        self.assertEqual(calculate_segment_risk(0, 0, rain_rate_in_hr=1.10), RiskLevel.NO_TRAVEL)

    def test_snow_thresholds(self):
        # Low <0.5 | Moderate 0.5–1.0 | High 1.0–2.0 | Severe 2.0–3.0 | No Travel >3.0
        self.assertEqual(calculate_segment_risk(0, 0, snow_rate_in_hr=0.2), RiskLevel.LOW)
        self.assertEqual(calculate_segment_risk(0, 0, snow_rate_in_hr=0.7), RiskLevel.MODERATE)
        self.assertEqual(calculate_segment_risk(0, 0, snow_rate_in_hr=1.5), RiskLevel.HIGH)
        self.assertEqual(calculate_segment_risk(0, 0, snow_rate_in_hr=2.5), RiskLevel.SEVERE)
        self.assertEqual(calculate_segment_risk(0, 0, snow_rate_in_hr=3.5), RiskLevel.NO_TRAVEL)

    def test_combined_hazards(self):
        # Wind Low, Rain Moderate -> Moderate
        self.assertEqual(calculate_segment_risk(10, 10000, rain_rate_in_hr=0.15), RiskLevel.MODERATE)
        # Wind High, Snow Severe -> Severe
        self.assertEqual(calculate_segment_risk(35, 10000, snow_rate_in_hr=2.5), RiskLevel.SEVERE)
        # Wind High (escalated to Severe by weight), Rain Moderate -> Severe
        self.assertEqual(calculate_segment_risk(35, 45000, rain_rate_in_hr=0.15), RiskLevel.SEVERE)
        # Snow No Travel, Wind Low -> No Travel
        self.assertEqual(calculate_segment_risk(10, 10000, snow_rate_in_hr=4.0), RiskLevel.NO_TRAVEL)

    def test_ranking_priority(self):
        # 1. No Travel miles
        r_nt = RouteMetrics("NT", 10, 100, [SegmentRisk(1, 60, 0, 0, RiskLevel.NO_TRAVEL)])
        r_ok = RouteMetrics("OK", 10, 100, [SegmentRisk(100, 45, 0, 0, RiskLevel.SEVERE)])
        self.assertEqual(rank_routes([r_nt, r_ok])[0].route_id, "OK")

        # 2. Severe miles
        r_s1 = RouteMetrics("S1", 10, 100, [SegmentRisk(10, 45, 0, 0, RiskLevel.SEVERE)])
        r_s2 = RouteMetrics("S2", 10, 100, [SegmentRisk(5, 45, 0, 0, RiskLevel.SEVERE)])
        self.assertEqual(rank_routes([r_s1, r_s2])[0].route_id, "S2")

        # 3. High miles
        r_h1 = RouteMetrics("H1", 10, 100, [SegmentRisk(0, 0, 0, 0, RiskLevel.LOW), SegmentRisk(20, 35, 0, 0, RiskLevel.HIGH)])
        r_h2 = RouteMetrics("H2", 10, 100, [SegmentRisk(0, 0, 0, 0, RiskLevel.LOW), SegmentRisk(10, 35, 0, 0, RiskLevel.HIGH)])
        self.assertEqual(rank_routes([r_h1, r_h2])[0].route_id, "H2")

    def test_tie_breakers(self):
        # 4. Weighted avg risk
        # R1: 50 miles MODERATE (1), 50 miles LOW (0) -> 0.5 avg
        # R2: 40 miles MODERATE (1), 60 miles LOW (0) -> 0.4 avg
        r1 = RouteMetrics("R1", 10, 100, [SegmentRisk(50, 25, 0, 0, RiskLevel.MODERATE), SegmentRisk(50, 0, 0, 0, RiskLevel.LOW)])
        r2 = RouteMetrics("R2", 10, 100, [SegmentRisk(40, 25, 0, 0, RiskLevel.MODERATE), SegmentRisk(60, 0, 0, 0, RiskLevel.LOW)])
        self.assertEqual(rank_routes([r1, r2])[0].route_id, "R2")

        # 5. Duration
        r_fast = RouteMetrics("Fast", 10, 100, [SegmentRisk(100, 0, 0, 0, RiskLevel.LOW)])
        r_slow = RouteMetrics("Slow", 12, 100, [SegmentRisk(100, 0, 0, 0, RiskLevel.LOW)])
        self.assertEqual(rank_routes([r_fast, r_slow])[0].route_id, "Fast")

if __name__ == "__main__":
    unittest.main()
