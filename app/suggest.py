"""Time-of-day / weather aware suggestions (bonus)."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import config, geo
from .catalog import dish_dict, dish_out, distance_for, user_location
from .db import db
from .errors import guarded
from .guardrails import check_dish
from .schemas import SuggestResult, Suggestion

IST = timezone(timedelta(hours=5, minutes=30))
_WEATHER_CACHE: dict[tuple, tuple[float, dict | None]] = {}

TIME_KEYWORDS = {
    "breakfast": (["dosa", "idli", "chilla", "pongal", "sandwich", "toast", "pancake", "chai", "coffee"], "it's breakfast time"),
    "lunch": (["thali", "biryani", "rice", "dal", "roti", "naan"], "it's lunch time"),
    "tea-time": (["samosa", "chaat", "momos", "fries", "chai", "sandwich", "roll"], "it's snack o'clock"),
    "dinner": (["paneer", "naan", "noodles", "pasta", "pizza", "biryani", "curry", "masala"], "it's dinner time"),
    "late-night": (["maggi", "pizza", "burger", "fries", "brownie", "ice cream", "roll"], "it's a late-night craving hour"),
}
WEATHER_KEYWORDS = {
    "rainy": (["chai", "samosa", "momos", "soup", "maggi", "coffee", "pav bhaji"], "it's raining"),
    "hot": (["shake", "cold coffee", "kulfi", "ice cream", "salad", "curd rice", "falooda"], "it's hot out"),
    "cold": (["soup", "chai", "biryani", "gulab jamun", "coffee", "kadhi"], "it's chilly"),
}


def time_of_day(now: datetime | None = None) -> str:
    h = (now or datetime.now(IST)).hour
    if 5 <= h < 11:
        return "breakfast"
    if 11 <= h < 15:
        return "lunch"
    if 15 <= h < 18:
        return "tea-time"
    if 18 <= h < 23:
        return "dinner"
    return "late-night"


def fetch_weather(lat: float, lng: float) -> dict | None:
    """Open-Meteo (no API key). Returns None on any failure so callers degrade gracefully."""
    if not config.WEATHER_ENABLED:
        return None
    key = (round(lat, 1), round(lng, 1))
    hit = _WEATHER_CACHE.get(key)
    if hit and time.time() - hit[0] < 900:
        return hit[1]
    data = None
    try:
        r = httpx.get("https://api.open-meteo.com/v1/forecast",
                      params={"latitude": lat, "longitude": lng, "current": "temperature_2m,precipitation,weather_code"}, timeout=3.0)
        r.raise_for_status()
        cur = r.json()["current"]
        code, temp, precip = cur.get("weather_code", 0), cur.get("temperature_2m"), cur.get("precipitation", 0) or 0
        rainy = precip > 0 or code in range(51, 68) or code in range(80, 83) or code >= 95
        cond = "rainy" if rainy else "hot" if (temp or 0) >= 34 else "cold" if (temp or 99) <= 16 else "pleasant"
        data = {"condition": cond, "temperature_c": temp}
    except Exception:
        data = None
    _WEATHER_CACHE[key] = (time.time(), data)
    return data


@guarded(SuggestResult)
def suggest_food(user: dict, limit: int = 5) -> SuggestResult:
    """Dish ideas that fit the time of day and the weather, filtered to be safe for this user."""
    tod = time_of_day()
    loc = user_location(user)
    weather = fetch_weather(*loc) if loc else None
    cond = weather["condition"] if weather else None
    kws, why = list(TIME_KEYWORDS[tod][0]), [TIME_KEYWORDS[tod][1]]
    if cond in WEATHER_KEYWORDS:
        kws = WEATHER_KEYWORDS[cond][0] + kws
        why.insert(0, WEATHER_KEYWORDS[cond][1])
    city = geo.normalize_city(user.get("city"))
    with db() as conn:
        rests = conn.execute("SELECT * FROM restaurants WHERE is_open=1" + (" AND city=?" if city else ""), (city,) if city else ()).fetchall()
        rest_by_id = {r["id"]: r for r in rests}
        dishes = conn.execute("SELECT * FROM dishes WHERE available=1 AND restaurant_id IN (%s)" %
                              ",".join("?" * len(rest_by_id)), list(rest_by_id)).fetchall() if rest_by_id else []
    scored = []
    for row in dishes:
        d = dish_dict(row)
        name = d["name"].lower()
        hit = next((i for i, k in enumerate(kws) if k in name), None)
        if hit is None or check_dish(user, d):
            continue
        r = rest_by_id[d["restaurant_id"]]
        km = distance_for(user, r)
        scored.append((hit - (d.get("rating") or 0), km or 3, d, r))
    scored.sort(key=lambda t: (t[0], t[1]))
    seen, out = set(), []
    for _, km, d, r in scored:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append(Suggestion(dish=dish_out(d, r, user, violations=[]), reason=f"{' and '.join(why)} - {d['name']} is a great fit"))
        if len(out) >= max(1, min(int(limit or 5), 10)):
            break
    headline = f"{why[0].capitalize()}" + (f" ({weather['temperature_c']}°C)" if weather and weather.get("temperature_c") is not None else "")
    return SuggestResult(time_of_day=tod, weather=cond, temperature_c=weather["temperature_c"] if weather else None,
                         headline=headline, suggestions=out)
