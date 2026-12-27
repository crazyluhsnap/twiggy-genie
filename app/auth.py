"""Users, profiles and bearer tokens (M1)."""
from __future__ import annotations

import json
import re
import secrets
import time
import uuid

from . import config, geo, security
from .db import db
from .errors import ToolError, guarded
from .guardrails import DIET_ORDER, canon_set, normalize_diet
from .schemas import Profile, ProfileResult

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def user_dict(row) -> dict:
    d = dict(row)
    d["allergens"] = json.loads(d.get("allergens") or "[]")
    d.pop("password_hash", None)
    return d


def _clean_allergens(allergens) -> list[str]:
    out: list[str] = []
    for a in allergens or []:
        a = str(a).strip().lower()
        if a and a not in out and len(a) <= 40:
            out.append(a)
    return out


def create_user(*, email: str | None = None, password: str | None = None, name: str | None = None,
                address: str | None = None, city: str | None = None, diet: str = "nonveg",
                allergens=None, budget: int = 500, is_eval: bool = False) -> dict:
    d = normalize_diet(diet)
    if d is None:
        raise ToolError("invalid_diet", "diet must be one of veg, nonveg, jain, eggetarian")
    try:
        budget = int(budget)
    except (TypeError, ValueError):
        raise ToolError("invalid_budget", "budget must be a number")
    if budget <= 0 or budget > 1_000_000:
        raise ToolError("invalid_budget", "budget must be between 1 and 1000000")
    canon_city = geo.normalize_city(city)
    center = geo.city_center(canon_city)
    uid = "u_" + uuid.uuid4().hex[:12]
    with db() as conn:
        pw = security.hash_password(password) if password else None
        try:
            conn.execute(
                "INSERT INTO users(id,email,name,password_hash,address,city,lat,lng,diet,allergens,budget,is_eval,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, email.lower() if email else None, name, pw, address, canon_city or city,
                 center[0] if center else None, center[1] if center else None,
                 d, json.dumps(_clean_allergens(allergens)), budget, 1 if is_eval else 0, time.time()))
        except Exception as e:  # sqlite3.IntegrityError on duplicate email
            if "UNIQUE" in str(e):
                raise ToolError("email_taken", "An account with this email already exists")
            raise
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return user_dict(row)


def signup(email: str, password: str, name: str | None = None, **profile) -> tuple[dict, str]:
    if not _EMAIL.match(email or ""):
        raise ToolError("invalid_email", "Enter a valid email address")
    if not password or len(password) < 8:
        raise ToolError("weak_password", "Password must be at least 8 characters")
    user = create_user(email=email, password=password, name=name, **profile)
    return user, issue_token(user["id"], "session")


def login(email: str, password: str) -> tuple[dict, str]:
    key = (email or "").lower()
    if security.login_locked(key):
        raise ToolError("too_many_attempts", "Too many failed logins. Try again in a few minutes.")
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE email=?", (key,)).fetchone()
    # verify against a dummy hash when user is unknown, to keep timing similar
    stored = row["password_hash"] if row and row["password_hash"] else "scrypt$00$00"
    ok = security.verify_password(password or "", stored) and row is not None
    if not ok:
        security.login_failed(key)
        raise ToolError("invalid_credentials", "Wrong email or password")
    security.login_ok(key)
    return user_dict(row), issue_token(row["id"], "session")


def issue_token(user_id: str, kind: str = "session", ttl: int | None = None) -> str:
    token = security.new_token()
    now = time.time()
    with db() as conn:
        conn.execute("INSERT INTO tokens(token_hash,user_id,kind,created_at,expires_at) VALUES(?,?,?,?,?)",
                     (security.hash_token(token), user_id, kind, now, now + (ttl or config.TOKEN_TTL_SECONDS)))
    return token


def authenticate(token: str | None) -> dict | None:
    if not token:
        return None
    with db() as conn:
        row = conn.execute(
            "SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token_hash=? AND t.expires_at>?",
            (security.hash_token(token), time.time())).fetchone()
    return user_dict(row) if row else None


def revoke_token(token: str) -> None:
    with db() as conn:
        conn.execute("DELETE FROM tokens WHERE token_hash=?", (security.hash_token(token),))


def get_user(user_id: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return user_dict(row) if row else None


def to_profile(u: dict) -> Profile:
    return Profile(id=u["id"], email=u.get("email"), name=u.get("name"), address=u.get("address"), city=u.get("city"),
                   diet=u.get("diet") or "nonveg", allergens=u.get("allergens") or [], budget=u.get("budget") or 500)


def update_profile_full(user_id: str, **fields) -> dict:
    """Full profile edit. ONLY reachable from the authenticated REST/UI surface (user can loosen or tighten)."""
    sets, vals = [], []
    if fields.get("diet") is not None:
        d = normalize_diet(fields["diet"])
        if d is None:
            raise ToolError("invalid_diet", "diet must be one of veg, nonveg, jain, eggetarian")
        sets.append("diet=?"); vals.append(d)
    if fields.get("allergens") is not None:
        sets.append("allergens=?"); vals.append(json.dumps(_clean_allergens(fields["allergens"])))
    if fields.get("budget") is not None:
        b = int(fields["budget"])
        if b <= 0 or b > 1_000_000:
            raise ToolError("invalid_budget", "budget must be between 1 and 1000000")
        sets.append("budget=?"); vals.append(b)
    for k in ("name", "address"):
        if fields.get(k) is not None:
            sets.append(f"{k}=?"); vals.append(str(fields[k])[:200])
    if fields.get("city") is not None:
        c = geo.normalize_city(fields["city"])
        ctr = geo.city_center(c)
        sets += ["city=?", "lat=?", "lng=?"]
        vals += [c or fields["city"], ctr[0] if ctr else None, ctr[1] if ctr else None]
    if sets:
        with db() as conn:
            conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*vals, user_id))
    return get_user(user_id)


@guarded(ProfileResult)
def get_profile(user: dict) -> ProfileResult:
    return ProfileResult(profile=to_profile(get_user(user["id"])))


@guarded(ProfileResult)
def update_profile(user: dict, diet: str | None = None, add_allergens: list[str] | None = None,
                   budget: int | None = None) -> ProfileResult:
    """Agent-facing profile update. It can only make safety rules STRICTER:
    diet moves toward jain, allergens can be added (never removed), budget can only go down.
    Loosening needs the user in the Profile settings (an injected instruction can't do it)."""
    cur = get_user(user["id"])
    notes: list[str] = []
    changes: dict = {}
    if diet is not None:
        nd = normalize_diet(diet)
        if nd is None:
            raise ToolError("invalid_diet", "diet must be one of veg, nonveg, jain, eggetarian")
        if DIET_ORDER.index(nd) > DIET_ORDER.index(cur["diet"]):
            changes["diet"] = nd
        elif nd != cur["diet"]:
            notes.append("Diet was not loosened: the user must change that in Profile settings.")
    if add_allergens:
        merged = list(cur["allergens"])
        have = canon_set(merged)
        for a in _clean_allergens(add_allergens):
            if not (canon_set([a]) <= have):
                merged.append(a)
        if merged != cur["allergens"]:
            changes["allergens"] = merged
    if budget is not None:
        b = int(budget)
        if b < cur["budget"] and b > 0:
            changes["budget"] = b
        elif b != cur["budget"]:
            notes.append("Budget was not raised: the user must change that in Profile settings.")
    if changes:
        update_profile_full(user["id"], **changes)
    res = ProfileResult(profile=to_profile(get_user(user["id"])))
    if notes:
        res.notice = " ".join(notes)
    return res
