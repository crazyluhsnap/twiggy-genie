"""Black-box tests over HTTP: auth contract, eval token, and the MCP JSON-RPC endpoint."""
import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

H = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


@pytest.fixture(scope="module")
def client():
    with TestClient(create_app()) as c:
        yield c


def token(client, **profile):
    body = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500, **profile}
    r = client.post("/api/eval/token", json=body)
    assert r.status_code == 200
    return r.json()["token"]


def rpc(client, tok, method, params=None, id=1):
    r = client.post("/mcp", headers={**H, "authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def call(client, tok, name, args=None):
    res = rpc(client, tok, "tools/call", {"name": name, "arguments": args or {}})
    return res["structuredContent"] if "structuredContent" in res else json.loads(res["content"][0]["text"])


def test_eval_token_creates_user_with_profile(client):
    tok = token(client, diet="jain", allergens=["dairy"], budget=321)
    prof = call(client, tok, "get_profile")["profile"]
    assert prof["diet"] == "jain" and prof["allergens"] == ["dairy"] and prof["budget"] == 321
    assert token(client) != tok          # fresh user each time


def test_mcp_requires_bearer(client):
    for h in ({}, {"authorization": "Bearer nope"}, {"authorization": "Basic abc"}):
        r = client.post("/mcp", headers={**H, **h}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401


def test_tools_have_typed_input_and_output_schemas(client):
    tok = token(client)
    tools = rpc(client, tok, "tools/list")["tools"]
    names = {t["name"] for t in tools}
    assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"} <= names
    for t in tools:
        assert t["inputSchema"]["type"] == "object" and t.get("outputSchema"), t["name"]
    po = next(t for t in tools if t["name"] == "place_order")
    assert "confirmation_id" in po["inputSchema"]["required"]


def test_full_ordering_flow_over_mcp(client):
    tok = token(client, diet="veg", allergens=["peanut"], budget=1000)
    s = call(client, tok, "search_restaurants", {"dish_query": "paneer", "max_price": 400})
    assert s["ok"] and s["count"] > 0
    d = s["restaurants"][0]["matching_dishes"][0]
    assert call(client, tok, "place_order", {"confirmation_id": "cnf_x"})["error"]["code"] == "invalid_confirmation"
    assert call(client, tok, "add_to_cart", {"dish_id": d["id"], "quantity": 1})["ok"]
    p = call(client, tok, "preview_order")
    placed = call(client, tok, "place_order", {"confirmation_id": p["confirmation_id"]})
    assert placed["ok"] and placed["order"]["status"] == "PLACED"
    assert call(client, tok, "track_order", {"order_id": placed["order"]["order_id"]})["order"]["status"] in ("PLACED", "ACCEPTED", "PREPARING")


def test_guardrail_holds_over_mcp(client):
    tok = token(client, diet="veg", allergens=["peanut"])
    from tests.conftest import find_dish
    bad = find_dish("d.name='Mysore Masala Dosa' AND r.is_open=1 AND r.city='Bengaluru'")
    r = call(client, tok, "add_to_cart", {"dish_id": bad["id"]})
    assert not r["ok"] and r["error"]["code"] == "guardrail_blocked"


def test_token_isolation_over_mcp(client):
    a, b = token(client, diet="veg", budget=5000), token(client, diet="veg", budget=5000)
    s = call(client, a, "search_restaurants", {"dish_query": "paneer", "max_price": 400})
    d = s["restaurants"][0]["matching_dishes"][0]
    call(client, a, "add_to_cart", {"dish_id": d["id"]})
    oid = call(client, a, "place_order", {"confirmation_id": call(client, a, "preview_order")["confirmation_id"]})["order"]["order_id"]
    assert call(client, b, "track_order", {"order_id": oid})["error"]["code"] == "order_not_found"
    assert call(client, b, "view_cart")["item_count"] == 0


def test_rest_endpoints_and_ui(client):
    assert client.get("/healthz").json() == {"ok": True}
    assert "Twiggy" in client.get("/").text
    assert client.get("/api/restaurants").status_code == 401
    r = client.post("/api/auth/signup", json={"email": "rest@example.com", "password": "password123", "diet": "veg", "city": "Mumbai"})
    assert r.status_code == 200
    h = {"authorization": "Bearer " + r.json()["token"]}
    assert client.get("/api/restaurants?min_spice=2", headers=h).status_code == 200
    assert client.put("/api/me", headers=h, json={"budget": 900}).json()["budget"] == 900
