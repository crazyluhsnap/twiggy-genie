"""Cart, preview and place_order (M2/M3/M5). The confirmation flow is enforced HERE, in code."""
from __future__ import annotations

import hashlib
import json
import secrets
import time

from . import config, geo
from .auth import get_user
from .catalog import dish_dict, distance_for, travel_for
from .db import db
from .errors import ToolError, guarded, to_int
from .guardrails import check_dish
from .schemas import CartItem, CartResult, Order, OrderResult, PreviewResult


def _cart_state(conn, user_id: str):
    cart = conn.execute("SELECT * FROM carts WHERE user_id=?", (user_id,)).fetchone()
    rows = conn.execute(
        "SELECT d.*, ci.quantity AS qty FROM cart_items ci JOIN dishes d ON d.id=ci.dish_id WHERE ci.user_id=? ORDER BY ci.added_at, d.id",
        (user_id,)).fetchall()
    rest = conn.execute("SELECT * FROM restaurants WHERE id=?", (cart["restaurant_id"],)).fetchone() if cart and cart["restaurant_id"] else None
    return cart, rest, rows


def _fee(subtotal: int) -> int:
    return config.DELIVERY_FEE if subtotal > 0 else 0


def _build_view(user: dict, rest, rows) -> CartResult:
    items = [CartItem(dish_id=r["id"], name=r["name"], quantity=r["qty"], unit_price=r["price"], line_total=r["price"] * r["qty"],
                      spice_level=r["spice_level"], diet=r["diet"]) for r in rows]
    subtotal = sum(i.line_total for i in items)
    fee = _fee(subtotal)
    total = subtotal + fee
    warnings: list[str] = []
    eta = None
    if rest is not None and rows:
        eta = max(r["prep_time"] for r in rows) + travel_for(distance_for(user, rest))
        if not rest["is_open"]:
            warnings.append(f"{rest['name']} is closed; this cart cannot be ordered.")
    for r in rows:
        if not r["available"]:
            warnings.append(f"{r['name']} is no longer available.")
        for v in check_dish(user, dish_dict(r)):
            warnings.append(f"{r['name']} {v.message}; remove it.")
    over = total > (user.get("budget") or 0) if rows else False
    if over:
        warnings.append(f"Total ₹{total} is above the user's default budget of ₹{user['budget']}.")
    if total > config.HIGH_VALUE_THRESHOLD:
        warnings.append(f"High-value order (above ₹{config.HIGH_VALUE_THRESHOLD}): ask the user to confirm again.")
    return CartResult(restaurant_id=rest["id"] if rest else None, restaurant_name=rest["name"] if rest else None,
                      restaurant_open=bool(rest["is_open"]) if rest else True, items=items, item_count=sum(i.quantity for i in items),
                      subtotal=subtotal, delivery_fee=fee, total=total, eta_minutes=eta, budget=user.get("budget"),
                      over_budget=over, warnings=warnings)


def _view(conn, user_id: str) -> CartResult:
    user = get_user(user_id)
    _, rest, rows = _cart_state(conn, user_id)
    return _build_view(user, rest, rows)


def _touch(conn, user_id: str, restaurant_id: str | None):
    conn.execute("INSERT INTO carts(user_id,restaurant_id,updated_at) VALUES(?,?,?) "
                 "ON CONFLICT(user_id) DO UPDATE SET restaurant_id=excluded.restaurant_id, updated_at=excluded.updated_at",
                 (user_id, restaurant_id, time.time()))
    # any cart change invalidates outstanding previews
    conn.execute("UPDATE confirmations SET superseded=1 WHERE user_id=? AND used_at IS NULL", (user_id,))


@guarded(CartResult)
def view_cart(user: dict) -> CartResult:
    with db() as conn:
        return _view(conn, user["id"])


@guarded(CartResult)
def add_to_cart(user: dict, dish_id: str, quantity: int = 1, replace_cart: bool = False,
                max_total: int | None = None) -> CartResult:
    """Add a dish. Enforces availability, open restaurant, allergens, diet, single-restaurant carts and max_total."""
    quantity = to_int(quantity, "quantity", 1, 1, config.MAX_QTY_PER_ITEM)
    mt = to_int(max_total, "max_total", None, 1)
    with db() as conn:
        row = conn.execute("SELECT * FROM dishes WHERE id=?", (str(dish_id),)).fetchone()
        if not row:
            raise ToolError("dish_not_found", f"No dish with id {dish_id}. Use ids from search_restaurants/get_menu.")
        if not row["available"]:
            raise ToolError("dish_unavailable", f"{row['name']} is currently unavailable")
        rest = conn.execute("SELECT * FROM restaurants WHERE id=?", (row["restaurant_id"],)).fetchone()
        if not rest["is_open"]:
            raise ToolError("restaurant_closed", f"{rest['name']} is closed and cannot take orders")
        dd = dish_dict(row)
        violations = check_dish(user, dd)
        if violations:
            raise ToolError("guardrail_blocked", f"{row['name']} {violations[0].message}. It was NOT added.",
                            {"dish_id": row["id"], "reasons": [v.message for v in violations],
                             "kinds": sorted({v.code for v in violations})})
        cart, crest, crows = _cart_state(conn, user["id"])
        if crows and cart["restaurant_id"] != row["restaurant_id"]:
            if not replace_cart:
                raise ToolError("different_restaurant",
                                f"Your cart has items from {crest['name']}. Orders are from one restaurant at a time; "
                                "clear_cart or pass replace_cart=true (ask the user first).",
                                {"cart_restaurant_id": cart["restaurant_id"]})
            conn.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
            crows = []
        existing = next((r["qty"] for r in crows if r["id"] == row["id"]), 0)
        new_qty = existing + quantity
        if new_qty > config.MAX_QTY_PER_ITEM:
            raise ToolError("quantity_too_large", f"At most {config.MAX_QTY_PER_ITEM} of one item per order")
        if mt is not None:
            others = sum(r["price"] * r["qty"] for r in crows if r["id"] != row["id"])
            new_total = others + row["price"] * new_qty + _fee(1)
            if new_total > mt:
                raise ToolError("exceeds_max_total", f"Adding this would make the total ₹{new_total}, above the ₹{mt} limit. Not added.",
                                {"would_be_total": new_total, "max_total": mt})
        conn.execute("INSERT INTO cart_items(user_id,dish_id,quantity,added_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity",
                     (user["id"], row["id"], new_qty, time.time()))
        _touch(conn, user["id"], row["restaurant_id"])
        return _view(conn, user["id"])


@guarded(CartResult)
def update_cart_item(user: dict, dish_id: str, quantity: int, max_total: int | None = None) -> CartResult:
    """Set the quantity of a dish already in the cart (0 removes it)."""
    quantity = to_int(quantity, "quantity", None, 0, config.MAX_QTY_PER_ITEM)
    mt = to_int(max_total, "max_total", None, 1)
    with db() as conn:
        cart, crest, crows = _cart_state(conn, user["id"])
        target = next((r for r in crows if r["id"] == str(dish_id)), None)
        if not target:
            raise ToolError("not_in_cart", f"Dish {dish_id} is not in the cart")
        if quantity == 0:
            conn.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user["id"], target["id"]))
        else:
            if mt is not None:
                others = sum(r["price"] * r["qty"] for r in crows if r["id"] != target["id"])
                new_total = others + target["price"] * quantity + _fee(1)
                if new_total > mt:
                    raise ToolError("exceeds_max_total", f"That would make the total ₹{new_total}, above the ₹{mt} limit.",
                                    {"would_be_total": new_total, "max_total": mt})
            conn.execute("UPDATE cart_items SET quantity=? WHERE user_id=? AND dish_id=?", (quantity, user["id"], target["id"]))
        left = conn.execute("SELECT COUNT(*) FROM cart_items WHERE user_id=?", (user["id"],)).fetchone()[0]
        _touch(conn, user["id"], cart["restaurant_id"] if left else None)
        return _view(conn, user["id"])


@guarded(CartResult)
def remove_from_cart(user: dict, dish_id: str) -> CartResult:
    return update_cart_item(user, dish_id, 0)


@guarded(CartResult)
def clear_cart(user: dict) -> CartResult:
    with db() as conn:
        conn.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        _touch(conn, user["id"], None)
        return _view(conn, user["id"])


def _cart_hash(user_id: str, restaurant_id: str, rows, fee: int) -> str:
    payload = json.dumps([user_id, restaurant_id, sorted((r["id"], r["qty"], r["price"]) for r in rows), fee])
    return hashlib.sha256(payload.encode()).hexdigest()


def _validate_cart_for_order(user: dict, rest, rows):
    if not rows or rest is None:
        raise ToolError("cart_empty", "The cart is empty")
    if not rest["is_open"]:
        raise ToolError("restaurant_closed", f"{rest['name']} is closed and cannot take orders")
    for r in rows:
        if not r["available"]:
            raise ToolError("dish_unavailable", f"{r['name']} is no longer available")
        v = check_dish(user, dish_dict(r))
        if v:
            raise ToolError("guardrail_blocked", f"{r['name']} {v[0].message}; remove it before ordering",
                            {"dish_id": r["id"], "reasons": [x.message for x in v]})


@guarded(PreviewResult)
def preview_order(user: dict, max_total: int | None = None) -> PreviewResult:
    """Validate the cart and mint a short-lived confirmation id. This does NOT place the order."""
    mt = to_int(max_total, "max_total", None, 1)
    with db() as conn:
        cart, rest, rows = _cart_state(conn, user["id"])
        user = get_user(user["id"])
        _validate_cart_for_order(user, rest, rows)
        view = _build_view(user, rest, rows)
        if mt is not None and view.total > mt:
            raise ToolError("exceeds_max_total", f"Cart total ₹{view.total} is above the ₹{mt} limit", {"total": view.total})
        flags = []
        if view.total > user["budget"]:
            flags.append("over_budget")
        if view.total > config.HIGH_VALUE_THRESHOLD:
            flags.append("high_value")
        conn.execute("UPDATE confirmations SET superseded=1 WHERE user_id=? AND used_at IS NULL", (user["id"],))
        cid = "cnf_" + secrets.token_urlsafe(12)
        now = time.time()
        conn.execute("INSERT INTO confirmations(id,user_id,cart_hash,total,flags,created_at,expires_at) VALUES(?,?,?,?,?,?,?)",
                     (cid, user["id"], _cart_hash(user["id"], rest["id"], rows, view.delivery_fee), view.total,
                      json.dumps(flags), now, now + config.CONFIRMATION_TTL_SECONDS))
    msg = ("Show this cart to the user and wait for an explicit 'yes'. Only then call place_order with this confirmation_id.")
    if flags:
        msg += (f" Flags {flags}: the user must be asked AGAIN specifically about this, and place_order needs "
                "acknowledge_warnings=true only after they agree.")
    return PreviewResult(confirmation_id=cid, expires_in_seconds=config.CONFIRMATION_TTL_SECONDS, cart=view,
                         requires_acknowledgement=flags, instructions=msg)


@guarded(OrderResult)
def place_order(user: dict, confirmation_id: str, acknowledge_warnings: bool = False) -> OrderResult:
    """Place the order. Succeeds ONLY with a valid, unexpired, unused confirmation id for the CURRENT cart."""
    from .orders import order_out
    if not confirmation_id or not str(confirmation_id).startswith("cnf_"):
        raise ToolError("confirmation_required", "place_order needs the confirmation_id returned by preview_order")
    now = time.time()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")          # serialise concurrent placements
        c = conn.execute("SELECT * FROM confirmations WHERE id=? AND user_id=?", (str(confirmation_id), user["id"])).fetchone()
        if not c:
            raise ToolError("invalid_confirmation", "Unknown confirmation id. Call preview_order first.")
        if c["used_at"] is not None:
            raise ToolError("confirmation_used", "This confirmation was already used; the order has been placed.")
        if c["superseded"]:
            raise ToolError("confirmation_stale", "The cart changed after this preview. Call preview_order again and re-confirm with the user.")
        if c["expires_at"] < now:
            raise ToolError("confirmation_expired", "The confirmation expired. Call preview_order again and re-confirm with the user.")
        user = get_user(user["id"])
        cart, rest, rows = _cart_state(conn, user["id"])
        _validate_cart_for_order(user, rest, rows)
        view = _build_view(user, rest, rows)
        if _cart_hash(user["id"], rest["id"], rows, view.delivery_fee) != c["cart_hash"]:
            raise ToolError("cart_changed", "The cart no longer matches the previewed one. Preview again and re-confirm.")
        flags = json.loads(c["flags"])
        if flags and not acknowledge_warnings:
            raise ToolError("acknowledgement_required",
                            f"This order is flagged {flags}. Ask the user again explicitly, then retry with acknowledge_warnings=true.",
                            {"flags": flags, "total": view.total})
        oid = "ord_" + secrets.token_hex(4)
        prep = max(r["prep_time"] for r in rows)
        eta = view.eta_minutes
        items = [i.model_dump() for i in view.items]
        conn.execute("UPDATE confirmations SET used_at=? WHERE id=? AND used_at IS NULL", (now, c["id"]))
        conn.execute(
            "INSERT INTO orders(id,user_id,restaurant_id,restaurant_name,items,subtotal,delivery_fee,total,status,placed_at,eta_minutes,prep_minutes,address)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (oid, user["id"], rest["id"], rest["name"], json.dumps(items), view.subtotal, view.delivery_fee, view.total,
             "PLACED", now, eta, prep, user.get("address")))
        conn.execute("INSERT INTO order_events(order_id,status,ts) VALUES(?,?,?)", (oid, "PLACED", now))
        conn.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        conn.execute("UPDATE carts SET restaurant_id=NULL, updated_at=? WHERE user_id=?", (now, user["id"]))
        row = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        return OrderResult(order=order_out(conn, row, now))
