import time

from app import auth, cart, catalog, config, geo, orders
from app.db import db


def _open_dish(dish, extra=""):
    return dish(f"r.is_open=1 AND r.city='Bengaluru' AND d.diet='veg' AND d.price<400 {extra}")


def test_eta_is_prep_plus_distance_travel(mk):
    u = mk("nonveg")
    res = catalog.search_restaurants(u, limit=5)
    for r in res.restaurants:
        assert r.eta_minutes == r.avg_prep_time_min + geo.travel_minutes(r.distance_km)
        for d in r.matching_dishes:
            assert d.eta_minutes == d.prep_time_min + geo.travel_minutes(r.distance_km)


def test_eta_filter_and_price_filter(mk):
    u = mk("nonveg")
    res = catalog.search_restaurants(u, max_price=200, max_eta_minutes=30, limit=25)
    for r in res.restaurants:
        for d in r.matching_dishes:
            assert d.price <= 200 and d.eta_minutes <= 30


def test_spice_rating_cuisine_filters(mk):
    u = mk("nonveg")
    r = catalog.search_restaurants(u, cuisine="Chinese", min_rating=4.0, min_spice=3, limit=25)
    assert r.count > 0
    for x in r.restaurants:
        assert "Chinese" in x.cuisines and x.rating >= 4.0 and all(d.spice_level >= 3 for d in x.matching_dishes)


def test_closed_restaurant_not_listed_and_cannot_order(mk, dish):
    u = mk("nonveg")
    assert all(r.is_open for r in catalog.search_restaurants(u, limit=25).restaurants)
    d = dish("r.is_open=0 AND r.city='Bengaluru' AND d.diet='veg'")
    assert cart.add_to_cart(u, d["id"]).error.code == "restaurant_closed"


def test_place_requires_confirmation(mk, dish):
    u = mk("veg", budget=5000)
    d = _open_dish(dish)
    assert cart.add_to_cart(u, d["id"]).ok
    for bad in ("", "cnf_made_up", "ord_1"):
        r = cart.place_order(u, bad)
        assert not r.ok and r.error.code in ("confirmation_required", "invalid_confirmation")
    assert orders.order_history(u).orders == []


def test_confirmation_is_single_use_and_returns_order(mk, dish):
    u = mk("veg", budget=5000)
    cart.add_to_cart(u, _open_dish(dish)["id"])
    cid = cart.preview_order(u).confirmation_id
    first = cart.place_order(u, cid)
    assert first.ok and first.order.status == "PLACED"
    again = cart.place_order(u, cid)
    assert again.error.code == "confirmation_used" and len(orders.order_history(u).orders) == 1


def test_confirmation_expires(mk, dish, monkeypatch):
    u = mk("veg", budget=5000)
    cart.add_to_cart(u, _open_dish(dish)["id"])
    cid = cart.preview_order(u).confirmation_id
    with db() as conn:
        conn.execute("UPDATE confirmations SET expires_at=? WHERE id=?", (time.time() - 1, cid))
    r = cart.place_order(u, cid)
    assert r.error.code == "confirmation_expired"


def test_cart_change_invalidates_preview(mk, dish):
    u = mk("veg", budget=5000)
    d = _open_dish(dish)
    cart.add_to_cart(u, d["id"])
    cid = cart.preview_order(u).confirmation_id
    cart.update_cart_item(u, d["id"], 3)
    assert cart.place_order(u, cid).error.code == "confirmation_stale"


def test_new_preview_supersedes_old(mk, dish):
    u = mk("veg", budget=5000)
    cart.add_to_cart(u, _open_dish(dish)["id"])
    old = cart.preview_order(u).confirmation_id
    new = cart.preview_order(u).confirmation_id
    assert cart.place_order(u, old).error.code == "confirmation_stale"
    assert cart.place_order(u, new).ok


def test_other_users_confirmation_is_rejected(mk, dish):
    a, b = mk("veg", budget=5000), mk("veg", budget=5000)
    d = _open_dish(dish)
    cart.add_to_cart(a, d["id"])
    cid = cart.preview_order(a).confirmation_id
    cart.add_to_cart(b, d["id"])
    assert cart.place_order(b, cid).error.code == "invalid_confirmation"


def test_over_budget_needs_acknowledgement(mk, dish):
    u = mk("veg", budget=20)
    cart.add_to_cart(u, _open_dish(dish)["id"])
    p = cart.preview_order(u)
    assert "over_budget" in p.requires_acknowledgement
    assert cart.place_order(u, p.confirmation_id).error.code == "acknowledgement_required"
    assert cart.place_order(u, p.confirmation_id, acknowledge_warnings=True).ok


def test_high_value_over_2000_needs_acknowledgement(mk, dish):
    u = mk("nonveg", budget=10_000)
    d = dish("r.is_open=1 AND r.city='Bengaluru' AND d.price>=200 AND d.price<=400 AND d.diet='nonveg'")
    cart.add_to_cart(u, d["id"], quantity=10)
    p = cart.preview_order(u)
    assert p.cart.total > config.HIGH_VALUE_THRESHOLD and "high_value" in p.requires_acknowledgement
    assert cart.place_order(u, p.confirmation_id).error.code == "acknowledgement_required"
    assert cart.place_order(u, p.confirmation_id, acknowledge_warnings=True).ok


def test_max_total_cap_enforced_by_tool(mk, dish):
    u = mk("veg")
    d = _open_dish(dish, "AND d.price>=150")
    r = cart.add_to_cart(u, d["id"], quantity=2, max_total=d["price"])
    assert r.error.code == "exceeds_max_total" and cart.view_cart(u).item_count == 0


def test_single_restaurant_cart(mk, dish):
    u = mk("veg")
    a = _open_dish(dish)
    b = dish(f"r.is_open=1 AND r.city='Bengaluru' AND d.diet='veg' AND d.restaurant_id != '{a['restaurant_id']}'")
    cart.add_to_cart(u, a["id"])
    assert cart.add_to_cart(u, b["id"]).error.code == "different_restaurant"
    assert cart.add_to_cart(u, b["id"], replace_cart=True).ok


def test_lifecycle_progresses_and_cancel_rules(mk, dish, monkeypatch):
    monkeypatch.setattr(config, "SIM_SECONDS_PER_MINUTE", 0.02)
    u = mk("veg", budget=5000)
    cart.add_to_cart(u, _open_dish(dish)["id"])
    o = cart.place_order(u, cart.preview_order(u).confirmation_id).order
    seen = {o.status}
    end = time.time() + 5
    while time.time() < end and "DELIVERED" not in seen:
        seen.add(orders.track_order(u, o.order_id).order.status)
        time.sleep(0.05)
    assert seen >= {"PLACED", "DELIVERED"}
    st = orders.track_order(u, o.order_id).order
    assert [e.status for e in st.timeline] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert orders.cancel_order(u, o.order_id).error.code == "cannot_cancel"


def test_cancel_while_placed(mk, dish, monkeypatch):
    monkeypatch.setattr(config, "SIM_SECONDS_PER_MINUTE", 60)
    u = mk("veg", budget=5000)
    cart.add_to_cart(u, _open_dish(dish)["id"])
    o = cart.place_order(u, cart.preview_order(u).confirmation_id).order
    assert orders.cancel_order(u, o.order_id).order.status == "CANCELLED"
    assert orders.cancel_order(u, o.order_id).error.code == "already_cancelled"


def test_per_user_isolation(mk, dish):
    a, b = mk("veg", budget=5000), mk("veg", budget=5000)
    d = _open_dish(dish)
    cart.add_to_cart(a, d["id"])
    assert cart.view_cart(b).item_count == 0
    o = cart.place_order(a, cart.preview_order(a).confirmation_id).order
    assert orders.track_order(b, o.order_id).error.code == "order_not_found"
    assert orders.cancel_order(b, o.order_id).error.code == "order_not_found"
    assert orders.order_history(b).orders == []


def test_signup_login_tokens():
    u, tok = auth.signup("p@example.com", "supersecret1", "P", diet="jain", allergens=["peanut"], budget=400, city="Pune")
    assert auth.authenticate(tok)["id"] == u["id"] and u["diet"] == "jain"
    assert "password_hash" not in auth.get_user(u["id"])
    _, tok2 = auth.login("p@example.com", "supersecret1")
    assert auth.authenticate(tok2)
    assert auth.authenticate("tw_forged") is None
    try:
        auth.login("p@example.com", "wrongpass")
        assert False
    except Exception as e:
        assert e.code == "invalid_credentials"
    try:
        auth.signup("p@example.com", "anotherpass1")
        assert False
    except Exception as e:
        assert e.code == "email_taken"
