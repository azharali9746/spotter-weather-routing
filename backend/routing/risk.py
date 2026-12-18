from enum import IntEnum
from dataclasses import dataclass
from typing import List

class RiskLevel(IntEnum):
    LOW = 0
    MODERATE = 1
    HIGH = 2
    SEVERE = 3
    NO_TRAVEL = 4

@dataclass
class SegmentRisk:
    distance_miles: float
    wind_speed_mph: float
    rain_rate_in_hr: float
    snow_rate_in_hr: float
    risk_level: RiskLevel

def calculate_segment_risk(
    wind_speed_mph: float, 
    load_weight_lb: float,
    rain_rate_in_hr: float = 0.0,
    snow_rate_in_hr: float = 0.0
) -> RiskLevel:
    """
    Implements Weather-Aware Truck Routing risk thresholds for wind, rain, and snow.
    Combines hazards by taking the max risk level, then applies wind load escalation.
    """
    # Wind base risk
    if wind_speed_mph >= 55:
        wind_risk = RiskLevel.NO_TRAVEL
    elif wind_speed_mph >= 45:
        wind_risk = RiskLevel.SEVERE
    elif wind_speed_mph >= 35:
        wind_risk = RiskLevel.HIGH
    elif wind_speed_mph >= 25:
        wind_risk = RiskLevel.MODERATE
    else:
        wind_risk = RiskLevel.LOW

    # Rain risk
    if rain_rate_in_hr > 1.0:
        rain_risk = RiskLevel.NO_TRAVEL
    elif rain_rate_in_hr >= 0.5:
        rain_risk = RiskLevel.SEVERE
    elif rain_rate_in_hr >= 0.25:
        rain_risk = RiskLevel.HIGH
    elif rain_rate_in_hr >= 0.10:
        rain_risk = RiskLevel.MODERATE
    else:
        rain_risk = RiskLevel.LOW

    # Snow risk
    if snow_rate_in_hr > 3.0:
        snow_risk = RiskLevel.NO_TRAVEL
    elif snow_rate_in_hr >= 2.0:
        snow_risk = RiskLevel.SEVERE
    elif snow_rate_in_hr >= 1.0:
        snow_risk = RiskLevel.HIGH
    elif snow_rate_in_hr >= 0.5:
        snow_risk = RiskLevel.MODERATE
    else:
        snow_risk = RiskLevel.LOW

    # Combine hazards (Max Risk)
    max_base_risk = max(wind_risk, rain_risk, snow_risk)

    # Wind Load Escalation Rules (Only escalate, never downgrade)
    # 45-54 mph + >30,000 lb -> No Travel
    if 45 <= wind_speed_mph < 55 and load_weight_lb > 30000:
        return RiskLevel.NO_TRAVEL
    
    # 35-44 mph + >40,000 lb -> Severe
    if 35 <= wind_speed_mph < 45 and load_weight_lb > 40000:
        return max(max_base_risk, RiskLevel.SEVERE)
    
    return max_base_risk

@dataclass
class RouteMetrics:
    route_id: str
    total_duration_hours: float
    total_distance_miles: float
    segments: List[SegmentRisk]

    @property
    def no_travel_miles(self) -> float:
        return sum(s.distance_miles for s in self.segments if s.risk_level == RiskLevel.NO_TRAVEL)

    @property
    def severe_miles(self) -> float:
        return sum(s.distance_miles for s in self.segments if s.risk_level == RiskLevel.SEVERE)

    @property
    def high_miles(self) -> float:
        return sum(s.distance_miles for s in self.segments if s.risk_level == RiskLevel.HIGH)

    @property
    def weighted_avg_risk(self) -> float:
        if not self.total_distance_miles:
            return 0.0
        total_weighted = sum(s.distance_miles * int(s.risk_level) for s in self.segments)
        return total_weighted / self.total_distance_miles

def rank_routes(routes: List[RouteMetrics]) -> List[RouteMetrics]:
    """
    Ranks routes based on priority:
    1. Disqualify No Travel (miles == 0)
    2. Fewest Severe miles
    3. Fewest High miles
    4. Lowest mile-weighted avg risk
    5. Shortest duration
    """
    # Note: "Disqualify" usually means pushing to the bottom or filtering. 
    # Here we sort such that routes with No Travel miles are last.
    
    def ranking_key(r: RouteMetrics):
        return (
            r.no_travel_miles > 0,  # False (0) comes before True (1)
            r.severe_miles,
            r.high_miles,
            r.weighted_avg_risk,
            r.total_duration_hours
        )

    return sorted(routes, key=ranking_key)
