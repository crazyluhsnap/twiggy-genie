"""Group orders (bonus): the host shares a link, friends add items without an account, the host imports them."""
from __future__ import annotations

import json
import secrets
import time

from . import cart as cartmod
from . import config
from .catalog import dish_dict
from .db import db
from .errors import ToolError, guarded, to_int
from .guardrails import canon_set, check_dish, normalize_diet, sanitize_text
from .schemas import CartItem, GroupMember, GroupResult

MAX_ITEMS = 60


def _result(conn, group, skipped=None) -> GroupResult:
    rest = conn.execute("SELECT name FROM restaurants WHERE id=?", (group["restaurant_id"],)).fetchone()
    rows = conn.execute(
        "SELECT gi.member_name, gi.quantity, d.* FROM group_items gi JOIN dishes d ON d.id=gi.dish_id WHERE gi.code=? ORDER BY gi.id",
        (group["code"],)).fetchall()
    members: dict[str, list[CartItem]] = {}
    total = 0
    for r in rows:
        name, _ = sanitize_text(r["member_name"])
        name = name if name == r["member_name"] else "Guest"
        members.setdefault(name, []).append(CartItem(dish_id=r["id"], name=r["name"], quantity=r["quantity"], unit_price=r["price"],
                                                      line_total=r["price"] * r["quantity"], spice_level=r["spice_level"], diet=r["diet"]))
        total += r["price"] * r["quantity"]
    return GroupResult(code=group["code"], share_path=f"/g/{group['code']}", restaurant_id=group["restaurant_id"],
                       restaurant_name=rest["name"] if rest else None, status=group["status"],
                       members=[GroupMember(name=n, items=i) for n, i in members.items()], total=total, skipped=skipped or [])


@guarded(GroupResult)
def create_group_order(user: dict, restaurant_id: str) -> GroupResult:
    """Start a group order at a restaurant and get a link friends can open to add their own items."""
    with db() as conn:
        r = conn.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
        if not r:
            raise ToolError("restaurant_not_found", f"No restaurant with id {restaurant_id}")
        if not r["is_open"]:
            raise ToolError("restaurant_closed", f"{r['name']} is closed and cannot take orders")
        code = secrets.token_urlsafe(6).replace("-", "x").replace("_", "y")[:8].upper()
        conn.execute("INSERT INTO groups(code,owner_id,restaurant_id,created_at) VALUES(?,?,?,?)", (code, user["id"], restaurant_id, time.time()))
        return _result(conn, conn.execute("SELECT * FROM groups WHERE code=?", (code,)).fetchone())


def group_public_view(code: str) -> GroupResult:
    """Public (no auth) read of a group by its unguessable code."""
    with db() as conn:
        g = conn.execute("SELECT * FROM groups WHERE code=?", (code.upper(),)).fetchone()
        if not g:
            return GroupResult(ok=False, error={"code": "group_not_found", "message": "This group link is invalid"})
        return _result(conn, g)


def group_public_add(code: str, member_name: str, dish_id: str, quantity: int = 1, diet: str = "nonveg",
                     allergens: list[str] | None = None) -> GroupResult:
    """Public add used by friends. The item must be safe for the FRIEND's declared profile AND for the host's."""
    try:
        name = (member_name or "").strip()[:30]
        if not name:
            raise ToolError("invalid_name", "Enter your name")
        quantity = to_int(quantity, "quantity", 1, 1, 10)
        d = normalize_diet(diet) or "nonveg"
        allergens = [a for a in (allergens or []) if isinstance(a, str)][:10]
        with db() as conn:
            g = conn.execute("SELECT * FROM groups WHERE code=?", (code.upper(),)).fetchone()
            if not g:
                raise ToolError("group_not_found", "This group link is invalid")
            if g["status"] != "open":
                raise ToolError("group_closed", "This group order is closed")
            n = conn.execute("SELECT COUNT(*) FROM group_items WHERE code=?", (g["code"],)).fetchone()[0]
            if n >= MAX_ITEMS:
                raise ToolError("group_full", "This group order is full")
            row = conn.execute("SELECT * FROM dishes WHERE id=? AND restaurant_id=? AND available=1", (str(dish_id), g["restaurant_id"])).fetchone()
            if not row:
                raise ToolError("dish_not_found", "That dish is not on this restaurant's menu")
            dd = dish_dict(row)
            v = check_dish({"diet": d, "allergens": allergens}, dd)
            if v:
                raise ToolError("guardrail_blocked", f"{row['name']} {v[0].message}. Not added.", {"reasons": [x.message for x in v]})
            owner = conn.execute("SELECT diet, allergens FROM users WHERE id=?", (g["owner_id"],)).fetchone()
            ov = check_dish({"diet": owner["diet"], "allergens": json.loads(owner["allergens"])}, dd)
            if ov:
                raise ToolError("host_restriction", f"{row['name']} can't be ordered in this group ({ov[0].message.split(' (')[0]} for the host).")
            conn.execute("INSERT INTO group_items(code,member_name,diet,allergens,dish_id,quantity,added_at) VALUES(?,?,?,?,?,?,?)",
                         (g["code"], name, d, json.dumps(allergens), row["id"], quantity, time.time()))
            return _result(conn, g)
    except ToolError as e:
        return GroupResult(ok=False, error={"code": e.code, "message": e.message, "details": e.details})


@guarded(GroupResult)
def import_group_order(user: dict, code: str) -> GroupResult:
    """Host: copy everybody's items into the host's cart (guardrails re-checked for the host)."""
    with db() as conn:
        g = conn.execute("SELECT * FROM groups WHERE code=? AND owner_id=?", (code.upper(), user["id"])).fetchone()
        if not g:
            raise ToolError("group_not_found", "No such group order for you")
        items = conn.execute("SELECT dish_id, SUM(quantity) q FROM group_items WHERE code=? GROUP BY dish_id", (g["code"],)).fetchall()
    if not items:
        raise ToolError("group_empty", "Nobody has added anything yet")
    skipped, first = [], True
    for it in items:
        res = cartmod.add_to_cart(user, it["dish_id"], min(int(it["q"]), config.MAX_QTY_PER_ITEM), replace_cart=first)
        if res.ok:
            first = False
        else:
            skipped.append(res.error.message)
    with db() as conn:
        conn.execute("UPDATE groups SET status='imported' WHERE code=?", (g["code"],))
        out = _result(conn, conn.execute("SELECT * FROM groups WHERE code=?", (g["code"],)).fetchone(), skipped)
    out.notice = "Items were copied into your cart. Call preview_order and get the user's yes before placing."
    return out
