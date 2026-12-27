"""Load the catalogue (JSON or CSV) into SQLite, tolerating different field spellings.

Usage:  python -m app.seed [--restaurants PATH] [--dishes PATH] [--force]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

from . import config
from .db import db, init_db

_MEAT = ("chicken", "mutton", "lamb", "beef", "pork", "keema", "prawn", "shrimp", "fish", "meat", "crab")


def _pick(d: dict, *keys, default=None):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _list(v) -> list[str]:
    if v is None or v == "":
        return []
    if isinstance(v, list):
        return [str(x).strip().lower() for x in v if str(x).strip()]
    s = str(v).strip()
    if s.startswith("["):
        try:
            return [str(x).strip().lower() for x in json.loads(s)]
        except Exception:
            pass
    return [x.strip().lower() for x in re.split(r"[|,;]", s) if x.strip()]


def _bool(v, default=False) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "y", "t", "open", "veg")


def _diet(rec: dict) -> str:
    v = _pick(rec, "diet", "diet_type", "type", "veg_nonveg", "food_type")
    if isinstance(v, str):
        s = v.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
        if s in ("veg", "vegetarian"):
            return "veg"
        if s in ("egg", "eggetarian", "contains egg"):
            return "egg"
        if s in ("nonveg", "nonvegetarian"):
            return "nonveg"
    iv = _pick(rec, "is_veg", "veg", "vegetarian")
    if iv is not None:
        if _bool(iv):
            return "veg"
        name = str(rec.get("name", "")).lower()
        if "egg" in name and not any(m in name for m in _MEAT):
            return "egg"
        return "nonveg"
    return "nonveg"  # unknown -> most restrictive for vegetarians


def _load(path: Path) -> list[dict]:
    if path.suffix == ".json":
        data = json.loads(path.read_text())
        return data["items"] if isinstance(data, dict) and "items" in data else data
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def _find(base: Path, stem: str) -> Path | None:
    for ext in (".json", ".csv"):
        p = base / f"{stem}{ext}"
        if p.exists():
            return p
    return None


def load_catalogue(restaurants_path: Path | None = None, dishes_path: Path | None = None) -> tuple[int, int]:
    rp = restaurants_path or _find(config.DATA_DIR, "restaurants")
    dp = dishes_path or _find(config.DATA_DIR, "dishes")
    if not rp or not dp:
        raise FileNotFoundError(f"restaurants/dishes JSON or CSV not found in {config.DATA_DIR}. "
                                "Run python scripts/generate_seed.py or add the official files.")
    restaurants, dishes = _load(rp), _load(dp)
    init_db()
    with db() as conn:
        for r in restaurants:
            loc = r.get("location") if isinstance(r.get("location"), dict) else {}
            conn.execute(
                "INSERT OR REPLACE INTO restaurants(id,name,city,area,lat,lng,cuisines,rating,avg_prep_time,is_open,description,price_for_two)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(_pick(r, "id", "restaurant_id")), _pick(r, "name", "restaurant_name", default="Unnamed"),
                 _pick(r, "city"), _pick(r, "area", "locality", "neighbourhood"),
                 float(_pick(r, "lat", "latitude", default=loc.get("lat", 0)) or 0),
                 float(_pick(r, "lng", "lon", "longitude", default=loc.get("lng", loc.get("lon", 0))) or 0),
                 json.dumps([c.title() if c.islower() else c for c in _list(_pick(r, "cuisines", "cuisine"))]),
                 float(_pick(r, "rating", default=4.0)),
                 int(float(_pick(r, "avg_prep_time_min", "avg_prep_time", "prep_time_min", "prep_time", default=20))),
                 1 if _bool(_pick(r, "is_open", "open", "isOpen"), True) else 0,
                 _pick(r, "description", "about", default=""),
                 int(float(_pick(r, "price_for_two", "cost_for_two", default=0) or 0))))
        for d in dishes:
            conn.execute(
                "INSERT OR REPLACE INTO dishes(id,restaurant_id,name,description,category,price,diet,jain_friendly,spice_level,allergens,prep_time,rating,available)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(_pick(d, "id", "dish_id")), str(_pick(d, "restaurant_id", "restaurantId")),
                 _pick(d, "name", "dish_name", default="Unnamed"), _pick(d, "description", default=""),
                 _pick(d, "category", default=None), int(round(float(_pick(d, "price", "price_inr", default=0)))),
                 _diet(d), 1 if _bool(_pick(d, "jain_friendly", "jain", "is_jain"), False) else 0,
                 int(float(_pick(d, "spice_level", "spice", default=0) or 0)),
                 json.dumps(_list(_pick(d, "allergens", "allergen"))),
                 int(float(_pick(d, "prep_time_min", "prep_time", default=15) or 15)),
                 float(_pick(d, "rating", default=4.0) or 4.0),
                 1 if _bool(_pick(d, "available", "is_available"), True) else 0))
    return len(restaurants), len(dishes)


def seed_if_empty() -> None:
    init_db()
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    if n == 0:
        if _find(config.DATA_DIR, "restaurants") is None:
            import runpy
            runpy.run_path(str(config.BASE_DIR / "scripts" / "generate_seed.py"), run_name="__main__")
        load_catalogue()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--restaurants", type=Path)
    ap.add_argument("--dishes", type=Path)
    a = ap.parse_args()
    r, d = load_catalogue(a.restaurants, a.dishes)
    print(f"loaded {r} restaurants, {d} dishes into {config.DB_PATH}")
