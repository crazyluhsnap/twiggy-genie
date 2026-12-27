"""Restaurant search + menus (M2). Results are ALREADY filtered by the caller's diet/allergens."""
from __future__ import annotations

import json
import re

from . import config, geo
from .db import db
from .errors import ToolError, guarded, to_int
from .guardrails import check_dish, normalize_diet, sanitize_text, untrusted_note
from .schemas import Dish, MenuResult, Restaurant, SearchResult

DEFAULT_KM = 3.0


def user_location(user: dict):
    if user.get("lat") is not None and user.get("lng") is not None:
        return user["lat"], user["lng"]
    c = geo.city_center(geo.normalize_city(user.get("city")))
    return c


def dish_dict(row) -> dict:
    d = dict(row)
    d["allergens"] = json.loads(d.get("allergens") or "[]")
    d["jain_friendly"] = bool(d["jain_friendly"])
    d["prep_time_min"] = d.pop("prep_time")
    return d


def distance_for(user: dict, rest) -> float | None:
    loc = user_location(user)
    if not loc or rest["lat"] is None:
        return None
    return round(geo.haversine_km(loc[0], loc[1], rest["lat"], rest["lng"]), 2)


def travel_for(km: float | None) -> int:
    return geo.travel_minutes(km if km is not None else DEFAULT_KM)


def restaurant_out(row, user: dict, matching: list[Dish] | None = None) -> Restaurant:
    km = distance_for(user, row)
    desc, flagged = sanitize_text(row["description"])
    return Restaurant(
        id=row["id"], name=row["name"], city=row["city"], area=row["area"], cuisines=json.loads(row["cuisines"]),
        rating=row["rating"], is_open=bool(row["is_open"]), distance_km=km, avg_prep_time_min=row["avg_prep_time"],
        eta_minutes=row["avg_prep_time"] + travel_for(km), price_for_two=row["price_for_two"],
        description=desc, description_flagged=flagged, matching_dishes=matching or [])


def dish_out(d: dict, rest, user: dict, violations=None, km: float | None = None) -> Dish:
    desc, flagged = sanitize_text(d.get("description"))
    v = violations if violations is not None else check_dish(user, d)
    return Dish(
        id=d["id"], restaurant_id=d["restaurant_id"], restaurant_name=rest["name"], name=d["name"], description=desc,
        category=d.get("category"), price=d["price"], diet=d["diet"], jain_friendly=d["jain_friendly"],
        spice_level=d["spice_level"], allergens=d["allergens"], prep_time_min=d["prep_time_min"], rating=d.get("rating"),
        eta_minutes=d["prep_time_min"] + travel_for(km if km is not None else distance_for(user, rest)),
        safe_for_you=not v, unsafe_reasons=[x.message for x in v], description_flagged=flagged)


def _tokens(q: str | None) -> list[str]:
    toks = [t for t in re.split(r"[\s,/&]+", (q or "").lower()) if t]
    return [t[:-1] if len(t) > 3 and t.endswith("s") else t for t in toks]


def _as_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[,|]", v) if x.strip()]
    return [str(x) for x in v]


@guarded(SearchResult)
def search_restaurants(user: dict, query: str | None = None, cuisine: str | None = None, veg_only: bool = False,
                       max_price: int | None = None, min_rating: float | None = None,
                       max_eta_minutes: int | None = None, min_spice: int | None = None, max_spice: int | None = None,
                       dish_query: str | None = None, exclude_terms: list[str] | str | None = None,
                       sort_by: str = "relevance", limit: int = 8, include_closed: bool = False,
                       city: str | None = None) -> SearchResult:
    """Search open restaurants and the dishes in them that are SAFE for this user."""
    max_price = to_int(max_price, "max_price", None, 1)
    max_eta_minutes = to_int(max_eta_minutes, "max_eta_minutes", None, 1)
    min_spice = to_int(min_spice, "min_spice", None, 0, 5)
    max_spice = to_int(max_spice, "max_spice", None, 0, 5)
    limit = to_int(limit, "limit", 8, 1, 25)
    if sort_by not in ("relevance", "rating", "eta", "price"):
        raise ToolError("invalid_argument", "sort_by must be relevance, rating, eta or price")
    try:
        min_rating = float(min_rating) if min_rating is not None else None
    except (TypeError, ValueError):
        raise ToolError("invalid_argument", "min_rating must be a number")

    target_city = geo.normalize_city(city) or geo.normalize_city(user.get("city"))
    with db() as conn:
        if target_city:
            rrows = conn.execute("SELECT * FROM restaurants WHERE city=?", (target_city,)).fetchall()
        else:
            rrows = conn.execute("SELECT * FROM restaurants").fetchall()
        if not include_closed:
            rrows = [r for r in rrows if r["is_open"]]
        qtok = _tokens(query)
        ctok = _tokens(cuisine)
        out_r = []
        for r in rrows:
            hay = f"{r['name']} {r['cuisines']} {r['area'] or ''}".lower()
            if qtok and not all(t in hay for t in qtok):
                continue
            if ctok and not all(t in r["cuisines"].lower() for t in ctok):
                continue
            if min_rating is not None and (r["rating"] or 0) < min_rating:
                continue
            out_r.append(r)
        ids = [r["id"] for r in out_r]
        dishes_by_rest: dict[str, list[dict]] = {i: [] for i in ids}
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            q = f"SELECT * FROM dishes WHERE available=1 AND restaurant_id IN ({','.join('?' * len(chunk))})"
            for row in conn.execute(q, chunk):
                dishes_by_rest[row["restaurant_id"]].append(dish_dict(row))

    dtok = _tokens(dish_query)
    excl = [t.lower() for t in _as_list(exclude_terms)]
    dish_filters_active = any(x is not None and x is not False and x != [] for x in
                              (dish_query, max_price, max_eta_minutes, min_spice, max_spice, veg_only or None, excl or None))
    results: list[tuple[float, Restaurant]] = []
    for r in out_r:
        km = distance_for(user, r)
        matches: list[Dish] = []
        for d in dishes_by_rest[r["id"]]:
            if check_dish(user, d):
                continue                                           # never surface unsafe dishes
            if veg_only and d["diet"] != "veg":
                continue
            hay = f"{d['name']} {d.get('category') or ''}".lower()
            if dtok and not all(t in hay for t in dtok):
                continue
            if excl and any(t in f"{d['name']} {d.get('description') or ''}".lower() for t in excl):
                continue
            if max_price is not None and d["price"] > max_price:
                continue
            if min_spice is not None and d["spice_level"] < min_spice:
                continue
            if max_spice is not None and d["spice_level"] > max_spice:
                continue
            eta = d["prep_time_min"] + travel_for(km)
            if max_eta_minutes is not None and eta > max_eta_minutes:
                continue
            matches.append(dish_out(d, r, user, violations=[], km=km))
        if dish_filters_active and not matches:
            continue
        if not matches:  # no dish filters: show best-rated safe dishes as a preview
            safe = [dish_out(d, r, user, violations=[], km=km) for d in dishes_by_rest[r["id"]] if not check_dish(user, d)]
            matches = safe
        matches.sort(key=lambda m: (-(m.rating or 0), m.price))
        top = matches[:3]
        rest_out = restaurant_out(r, user, top)
        best_eta = min((m.eta_minutes or 999 for m in top), default=rest_out.eta_minutes or 999)
        cheapest = min((m.price for m in top), default=0)
        if sort_by == "rating":
            key = -(r["rating"] or 0)
        elif sort_by == "eta":
            key = best_eta
        elif sort_by == "price":
            key = cheapest
        else:  # relevance: quality first, nearer/faster slightly preferred, more matches slightly preferred
            key = -((r["rating"] or 0) * 2 - best_eta / 30 + min(len(matches), 5) * 0.1)
        results.append((key, rest_out))
    results.sort(key=lambda t: (t[0], t[1].name))
    picked = [r for _, r in results[:limit]]
    filters = {k: v for k, v in dict(query=query, cuisine=cuisine, veg_only=veg_only or None, max_price=max_price,
                                     min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
                                     max_spice=max_spice, dish_query=dish_query, exclude_terms=excl or None,
                                     sort_by=sort_by, city=target_city,
                                     applied_user_diet=user.get("diet"), applied_user_allergens=user.get("allergens")).items()
               if v not in (None, [], "")}
    return SearchResult(count=len(results), restaurants=picked, applied_filters=filters, notice=untrusted_note())


@guarded(MenuResult)
def get_menu(user: dict, restaurant_id: str, show_all: bool = False, category: str | None = None,
             max_price: int | None = None) -> MenuResult:
    """Menu of one restaurant. By default only dishes safe for the user are listed."""
    with db() as conn:
        r = conn.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
        if not r:
            raise ToolError("restaurant_not_found", f"No restaurant with id {restaurant_id}")
        rows = conn.execute("SELECT * FROM dishes WHERE restaurant_id=? ORDER BY category, rating DESC", (restaurant_id,)).fetchall()
    km = distance_for(user, r)
    max_price = to_int(max_price, "max_price", None, 1)
    out, hidden = [], 0
    for row in rows:
        d = dish_dict(row)
        v = check_dish(user, d)
        if category and category.lower() not in (d.get("category") or "").lower():
            continue
        if max_price is not None and d["price"] > max_price:
            continue
        if v and not show_all:
            hidden += 1
            continue
        out.append(dish_out(d, r, user, violations=v, km=km))
    res = MenuResult(restaurant=restaurant_out(r, user), dishes=out, hidden_unsafe_count=hidden, notice=untrusted_note())
    if not r["is_open"]:
        res.notice += " This restaurant is currently CLOSED and cannot take orders."
    return res
