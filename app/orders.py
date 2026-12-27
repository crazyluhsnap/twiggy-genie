"""Order lifecycle simulator, tracking, cancellation and history (M2, G2, G3)."""
from __future__ import annotations

import json
import time
from collections import Counter

from . import config
from .db import db
from .errors import ToolError, guarded
from .schemas import CartItem, HistoryResult, Order, OrderResult, TimelineEntry, Usual

STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = ("PLACED", "ACCEPTED")


def thresholds(row) -> dict[str, float]:
    """Simulated minutes after placement at which each stage begins."""
    eta, prep = row["eta_minutes"], row["prep_minutes"]
    accepted, preparing = 1.0, 2.0
    ofd = max(3.0, float(prep))
    delivered = max(ofd + 1.0, float(eta))
    return {"PLACED": 0.0, "ACCEPTED": accepted, "PREPARING": preparing, "OUT_FOR_DELIVERY": ofd, "DELIVERED": delivered}


def _elapsed_minutes(row, now: float) -> float:
    spm = config.SIM_SECONDS_PER_MINUTE
    if spm <= 0:
        return float("inf")
    return (now - row["placed_at"]) / spm


def status_at(row, now: float) -> str:
    if row["status"] == "CANCELLED":
        return "CANCELLED"
    el = _elapsed_minutes(row, now)
    cur = "PLACED"
    for s, t in thresholds(row).items():
        if el >= t:
            cur = s
    return cur


def refresh(conn, row, now: float | None = None):
    """Advance the order along its lifecycle (idempotent) and return the fresh row."""
    now = now or time.time()
    new = status_at(row, now)
    if new != row["status"] and new != "CANCELLED":
        spm = config.SIM_SECONDS_PER_MINUTE
        th = thresholds(row)
        for s in STAGES[: STAGES.index(new) + 1]:
            ts = row["placed_at"] + (th[s] * spm if spm > 0 else 0)
            conn.execute("INSERT OR IGNORE INTO order_events(order_id,status,ts) VALUES(?,?,?)", (row["id"], s, ts))
        conn.execute("UPDATE orders SET status=? WHERE id=?", (new, row["id"]))
        row = conn.execute("SELECT * FROM orders WHERE id=?", (row["id"],)).fetchone()
    return row


def order_out(conn, row, now: float | None = None) -> Order:
    now = now or time.time()
    row = refresh(conn, row, now)
    ev = conn.execute("SELECT status, ts FROM order_events WHERE order_id=? ORDER BY ts, id", (row["id"],)).fetchall()
    st = row["status"]
    remaining = None
    if st not in ("DELIVERED", "CANCELLED"):
        remaining = max(0, int(round(row["eta_minutes"] - _elapsed_minutes(row, now)))) if config.SIM_SECONDS_PER_MINUTE > 0 else 0
    elif st == "DELIVERED":
        remaining = 0
    return Order(
        order_id=row["id"], status=st, restaurant_id=row["restaurant_id"], restaurant_name=row["restaurant_name"],
        items=[CartItem(**i) for i in json.loads(row["items"])], subtotal=row["subtotal"], delivery_fee=row["delivery_fee"],
        total=row["total"], eta_minutes=row["eta_minutes"], remaining_minutes=remaining, placed_at=row["placed_at"],
        cancellable=st in CANCELLABLE,
        timeline=[TimelineEntry(status=e["status"], at=e["ts"], in_minutes=round((e["ts"] - row["placed_at"]) / config.SIM_SECONDS_PER_MINUTE, 1)
                                if config.SIM_SECONDS_PER_MINUTE > 0 else 0.0) for e in ev])


def _find_order(conn, user_id: str, order_id: str | None):
    if order_id:
        row = conn.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (str(order_id), user_id)).fetchone()   # per-user isolation
    else:
        row = conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY placed_at DESC LIMIT 1", (user_id,)).fetchone()
    if not row:
        raise ToolError("order_not_found", "No such order" if order_id else "You have no orders yet")
    return row


@guarded(OrderResult)
def track_order(user: dict, order_id: str | None = None) -> OrderResult:
    """Current status, timeline and remaining minutes. Defaults to the user's latest order."""
    with db() as conn:
        return OrderResult(order=order_out(conn, _find_order(conn, user["id"], order_id)))


@guarded(OrderResult)
def cancel_order(user: dict, order_id: str) -> OrderResult:
    """Cancel an order while it is PLACED or ACCEPTED; later it is too late."""
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = refresh(conn, _find_order(conn, user["id"], order_id))
        if row["status"] == "CANCELLED":
            raise ToolError("already_cancelled", "This order is already cancelled")
        if row["status"] not in CANCELLABLE:
            raise ToolError("cannot_cancel", f"Order is already {row['status']}; it can only be cancelled while PLACED or ACCEPTED",
                            {"status": row["status"]})
        now = time.time()
        conn.execute("UPDATE orders SET status='CANCELLED', cancelled_at=? WHERE id=?", (now, row["id"]))
        conn.execute("INSERT OR IGNORE INTO order_events(order_id,status,ts) VALUES(?,?,?)", (row["id"], "CANCELLED", now))
        return OrderResult(order=order_out(conn, conn.execute("SELECT * FROM orders WHERE id=?", (row["id"],)).fetchone()))


@guarded(HistoryResult)
def order_history(user: dict, limit: int = 10) -> HistoryResult:
    """Past orders plus the user's 'usual' (most frequent restaurant and basket) for one-tap reordering."""
    limit = max(1, min(int(limit or 10), 50))
    with db() as conn:
        rows = conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY placed_at DESC", (user["id"],)).fetchall()
        orders = [order_out(conn, r) for r in rows[:limit]]
    real = [r for r in rows if r["status"] != "CANCELLED"]
    usual = None
    if real:
        by_rest = Counter(r["restaurant_id"] for r in real)
        rid, n = by_rest.most_common(1)[0]
        dish_counts: Counter = Counter()
        sample: dict[str, dict] = {}
        for r in real:
            if r["restaurant_id"] != rid:
                continue
            for it in json.loads(r["items"]):
                dish_counts[it["dish_id"]] += 1
                sample[it["dish_id"]] = it
        top = [sample[d] for d, _ in dish_counts.most_common(3)]
        usual = Usual(restaurant_id=rid, restaurant_name=next(r["restaurant_name"] for r in real if r["restaurant_id"] == rid),
                      times_ordered=n, items=[CartItem(**i) for i in top])
    return HistoryResult(orders=orders, usual=usual)


def advance_active() -> int:
    """Called by the background simulator loop: progress every in-flight order."""
    n = 0
    with db() as conn:
        rows = conn.execute("SELECT * FROM orders WHERE status NOT IN ('DELIVERED','CANCELLED')").fetchall()
        for r in rows:
            before = r["status"]
            if refresh(conn, r)["status"] != before:
                n += 1
    return n
