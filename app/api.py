"""REST commerce API (M1, M2) plus the eval token endpoint and public group-order endpoints."""
from __future__ import annotations

import asyncio
import hmac
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import auth, cart, catalog, config, groups, orders, suggest
from .catalog import check_dish
from .errors import ToolError

router = APIRouter()


def current_user(authorization: str | None = Header(default=None)) -> dict:
    parts = (authorization or "").split(None, 1)
    token = parts[1].strip() if len(parts) == 2 and parts[0].lower() == "bearer" else None
    user = auth.authenticate(token)
    if not user:
        raise HTTPException(401, "Missing or invalid bearer token", headers={"WWW-Authenticate": "Bearer"})
    user["_token"] = token
    return user


def _raise(e: ToolError):
    status = 409 if e.code in ("email_taken",) else 401 if e.code in ("invalid_credentials",) else 429 if e.code == "too_many_attempts" else 400
    raise HTTPException(status, {"code": e.code, "message": e.message})


def _res(model):
    """Unwrap a tool-style result into HTTP semantics (ok=False -> 4xx)."""
    if getattr(model, "ok", True):
        return model
    e = model.error
    status = 404 if e.code.endswith("_not_found") else 409 if e.code in ("restaurant_closed", "confirmation_used", "confirmation_stale", "confirmation_expired", "cart_changed", "different_restaurant") else 422 if e.code == "guardrail_blocked" else 400
    return JSONResponse(status_code=status, content=model.model_dump(mode="json"))


class SignupIn(BaseModel):
    email: str
    password: str = Field(min_length=8)
    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str = "nonveg"
    allergens: list[str] = []
    budget: int = 500


class LoginIn(BaseModel):
    email: str
    password: str


class ProfileIn(BaseModel):
    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = None


@router.post("/api/auth/signup", tags=["auth"])
def signup(body: SignupIn):
    try:
        user, token = auth.signup(body.email, body.password, body.name, address=body.address, city=body.city,
                                  diet=body.diet, allergens=body.allergens, budget=body.budget)
    except ToolError as e:
        _raise(e)
    return {"token": token, "profile": auth.to_profile(user)}


@router.post("/api/auth/login", tags=["auth"])
def login(body: LoginIn):
    try:
        user, token = auth.login(body.email, body.password)
    except ToolError as e:
        _raise(e)
    return {"token": token, "profile": auth.to_profile(user)}


@router.post("/api/auth/logout", tags=["auth"])
def logout(user: dict = Depends(current_user)):
    auth.revoke_token(user["_token"])
    return {"ok": True}


@router.get("/api/me", tags=["profile"])
def me(user: dict = Depends(current_user)):
    return auth.to_profile(auth.get_user(user["id"]))


@router.put("/api/me", tags=["profile"])
def update_me(body: ProfileIn, user: dict = Depends(current_user)):
    try:
        u = auth.update_profile_full(user["id"], **body.model_dump(exclude_none=True))
    except (ToolError, ValueError) as e:
        if isinstance(e, ToolError):
            _raise(e)
        raise HTTPException(400, "invalid value")
    return auth.to_profile(u)


class EvalProfile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] = "nonveg"
    allergens: list[str] = []
    city: str | None = None
    budget: int = 500


@router.post("/api/eval/token", tags=["eval"], summary="Create a fresh user from a profile and return an MCP bearer token")
def eval_token(body: EvalProfile, x_eval_secret: str | None = Header(default=None)):
    if not config.ENABLE_EVAL_TOKEN:
        raise HTTPException(404, "disabled")
    if config.EVAL_TOKEN_SECRET and not hmac.compare_digest(x_eval_secret or "", config.EVAL_TOKEN_SECRET):
        raise HTTPException(403, "bad eval secret")
    try:
        user = auth.create_user(name="Eval user", city=body.city or "Bengaluru", diet=body.diet, allergens=body.allergens,
                                budget=body.budget, is_eval=True, address="Eval address")
    except ToolError as e:
        _raise(e)
    return {"token": auth.issue_token(user["id"], "eval", ttl=7 * 24 * 3600)}


# ---- commerce -----------------------------------------------------------------------------------------------
@router.get("/api/restaurants", tags=["catalog"])
def restaurants(query: str | None = None, cuisine: str | None = None, veg_only: bool = False, max_price: int | None = None,
                min_rating: float | None = None, max_eta_minutes: int | None = None, min_spice: int | None = None,
                max_spice: int | None = None, dish_query: str | None = None, sort_by: str = "relevance", limit: int = 10,
                include_closed: bool = False, user: dict = Depends(current_user)):
    return _res(catalog.search_restaurants(user, query=query, cuisine=cuisine, veg_only=veg_only, max_price=max_price,
                                           min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
                                           max_spice=max_spice, dish_query=dish_query, sort_by=sort_by, limit=limit,
                                           include_closed=include_closed))


@router.get("/api/restaurants/{rid}/menu", tags=["catalog"])
def menu(rid: str, show_all: bool = False, user: dict = Depends(current_user)):
    return _res(catalog.get_menu(user, rid, show_all=show_all))


@router.get("/api/cart", tags=["cart"])
def get_cart(user: dict = Depends(current_user)):
    return cart.view_cart(user)


class AddIn(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False
    max_total: int | None = None


@router.post("/api/cart/items", tags=["cart"])
def add_item(body: AddIn, user: dict = Depends(current_user)):
    return _res(cart.add_to_cart(user, **body.model_dump()))


@router.patch("/api/cart/items/{dish_id}", tags=["cart"])
def set_qty(dish_id: str, quantity: int, user: dict = Depends(current_user)):
    return _res(cart.update_cart_item(user, dish_id, quantity))


@router.delete("/api/cart", tags=["cart"])
def clear(user: dict = Depends(current_user)):
    return cart.clear_cart(user)


@router.post("/api/orders/preview", tags=["orders"])
def preview(user: dict = Depends(current_user)):
    return _res(cart.preview_order(user))


class PlaceIn(BaseModel):
    confirmation_id: str
    acknowledge_warnings: bool = False


@router.post("/api/orders", tags=["orders"])
def place(body: PlaceIn, user: dict = Depends(current_user)):
    return _res(cart.place_order(user, body.confirmation_id, body.acknowledge_warnings))


@router.get("/api/orders", tags=["orders"])
def history(user: dict = Depends(current_user)):
    return orders.order_history(user)


@router.get("/api/orders/{oid}", tags=["orders"])
def get_order(oid: str, user: dict = Depends(current_user)):
    return _res(orders.track_order(user, oid))


@router.post("/api/orders/{oid}/cancel", tags=["orders"])
def cancel(oid: str, user: dict = Depends(current_user)):
    return _res(orders.cancel_order(user, oid))


@router.get("/api/suggestions", tags=["catalog"])
def suggestions(user: dict = Depends(current_user)):
    return suggest.suggest_food(user)


# ---- group orders: public by unguessable code ------------------------------------------------------------------
class GroupAddIn(BaseModel):
    member_name: str
    dish_id: str
    quantity: int = 1
    diet: str = "nonveg"
    allergens: list[str] = []


@router.get("/api/groups/{code}", tags=["groups"])
def group_get(code: str):
    return _res(groups.group_public_view(code))


@router.get("/api/groups/{code}/menu", tags=["groups"])
def group_menu(code: str, diet: str = "nonveg", allergens: str = ""):
    from .db import db
    g = groups.group_public_view(code)
    if not g.ok:
        return _res(g)
    host = None
    with db() as conn:
        row = conn.execute("SELECT owner_id FROM groups WHERE code=?", (code.upper(),)).fetchone()
        host = auth.get_user(row["owner_id"])
    from .guardrails import normalize_diet
    # a friend sees what is safe for THEIR declared profile AND what the host can have
    friend = {"diet": normalize_diet(diet) or "nonveg", "allergens": [a for a in allergens.split(",") if a.strip()]}
    m = catalog.get_menu(host, g.restaurant_id)
    m.dishes = [d for d in m.dishes if not check_dish(friend, d.model_dump())]
    return m


@router.post("/api/groups/{code}/items", tags=["groups"])
def group_add(code: str, body: GroupAddIn):
    return _res(groups.group_public_add(code, body.member_name, body.dish_id, body.quantity, body.diet, body.allergens))


@router.post("/api/groups/{code}/import", tags=["groups"])
def group_import(code: str, user: dict = Depends(current_user)):
    return _res(groups.import_group_order(user, code))


@router.post("/api/groups", tags=["groups"])
def group_create(restaurant_id: str, user: dict = Depends(current_user)):
    return _res(groups.create_group_order(user, restaurant_id))
