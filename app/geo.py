"""Cities, distance and delivery-time maths."""
import math

from . import config

CITIES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
_ALIASES = {
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru", "blr": "Bengaluru",
    "mumbai": "Mumbai", "bombay": "Mumbai",
    "delhi": "Delhi", "new delhi": "Delhi", "ncr": "Delhi",
    "hyderabad": "Hyderabad", "hyd": "Hyderabad",
    "chennai": "Chennai", "madras": "Chennai",
    "pune": "Pune", "poona": "Pune",
}


def normalize_city(name: str | None) -> str | None:
    if not name:
        return None
    key = name.strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    for alias, city in _ALIASES.items():
        if alias in key:
            return city
    return None


def city_center(city: str | None):
    return CITIES.get(city) if city else None


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(km: float) -> int:
    """Distance-based travel time: road distance / average courier speed, rounded up."""
    return max(1, math.ceil(km * config.ROAD_FACTOR / config.AVG_SPEED_KMPH * 60))


def eta_minutes(prep_minutes: int, km: float) -> int:
    """Delivery ETA = prep time + distance-based travel time."""
    return int(prep_minutes) + travel_minutes(km)
