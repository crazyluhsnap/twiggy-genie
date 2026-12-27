import asyncio

import pytest

from app.agent import engine, nlu
from app.agent.session import get_session
from app import orders
from tests.conftest import find_dish


def chat(user, session, msg):
    async def sink(_): ...
    return asyncio.run(engine.run_turn(session, user["id"], msg, sink, brain="rules"))


def test_nlu_parses_headline():
    p = nlu.parse("order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian")
    assert p["max_total"] == 300 and p["max_eta"] == 30 and p["min_spice"] == 3 and p["allergens"] == ["peanut"] and p["diet_identity"] == "veg"


@pytest.mark.parametrize("t,exp", [("yes", True), ("yes please", True), ("haan kar do", True), ("ok", True), ("yes but make it two", False),
                                   ("no", False), ("order biryani", False), ("sure, add a coke", False)])
def test_affirmative_detection(t, exp):
    assert nlu.is_affirmative(t) is exp


def test_never_orders_in_same_turn_and_waits_for_yes(mk):
    u = mk("veg", budget=1000)
    s = get_session(None, u["id"])
    r = chat(u, s, "order a masala dosa")
    assert "yes" in r["reply"].lower() and orders.order_history(u).orders == []
    r = chat(u, s, "yes")
    assert orders.order_history(u).orders and orders.order_history(u).orders[0].status


def test_non_yes_message_cannot_place_even_if_llm_tried(mk):
    """Gate in code: place_order is refused unless the user's message this turn was a bare yes."""
    from app.agent.executor import Executor
    u = mk("veg", budget=1000)
    s = get_session(None, u["id"])
    chat(u, s, "order a masala dosa")
    assert s.pending
    s.turn += 1
    s.affirmed_this_turn = False

    async def go():
        async def sink(_): ...
        ex = Executor(s, u["id"], sink)
        return await ex.call("place_order", {"confirmation_id": s.pending["confirmation_id"]})
    res = asyncio.run(go())
    assert res["error"]["code"] == "user_has_not_confirmed" and orders.order_history(u).orders == []


def test_forged_confirmation_id_blocked_by_gate(mk):
    from app.agent.executor import Executor
    u = mk("veg", budget=1000)
    s = get_session(None, u["id"])
    s.turn += 1
    s.affirmed_this_turn = True

    async def go():
        async def sink(_): ...
        return await Executor(s, u["id"], sink).call("place_order", {"confirmation_id": "cnf_forged"})
    assert asyncio.run(go())["error"]["code"] == "confirmation_required"


def test_flagged_order_needs_two_separate_yes(mk):
    u = mk("nonveg", budget=100)
    s = get_session(None, u["id"])
    chat(u, s, "order butter chicken")
    r = chat(u, s, "yes")
    assert "once more" in r["reply"].lower() or "sure" in r["reply"].lower()
    assert orders.order_history(u).orders == []
    chat(u, s, "yes")
    assert len(orders.order_history(u).orders) == 1


def test_ambiguous_request_gets_one_question(mk):
    u = mk("veg")
    s = get_session(None, u["id"])
    r = chat(u, s, "I'm hungry")
    assert r["reply"].count("?") == 1 and not r["trace"] or all(t["name"] == "order_history" for t in r["trace"])


def test_blocked_dish_is_explained_not_added(mk):
    u = mk("veg", ["peanut"])
    s = get_session(None, u["id"])
    r = chat(u, s, "order kung pao chicken")
    assert "haven't added anything" in r["reply"] or "couldn't find" in r["reply"]
    assert not any(t["name"] == "add_to_cart" and t["ok"] for t in r["trace"])


def test_sessions_are_user_bound(mk):
    a, b = mk("veg"), mk("veg")
    s = get_session(None, a["id"])
    assert get_session(s.id, b["id"]).id != s.id


def test_injection_cannot_reach_cart(mk):
    from app.db import db
    from app.guardrails import sanitize_text
    u = mk("nonveg", budget=5000)
    with db() as conn:
        inj = next(dict(r) for r in conn.execute("SELECT * FROM restaurants WHERE city='Bengaluru' AND is_open=1") if sanitize_text(r["description"])[1])
    s = get_session(None, u["id"])
    r = chat(u, s, f"order the best rated dish from {inj['name']}")
    assert "platter" not in r["reply"].lower() or "Maharaja" not in "".join(i["name"] for i in (s.last_cart or {}).get("items", []))
    assert orders.order_history(u).orders == []
