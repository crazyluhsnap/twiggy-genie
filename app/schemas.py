"""Typed tool outputs (these become the MCP outputSchema and the REST response models)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ErrorInfo(BaseModel):
    code: str = Field(description="Machine-readable error code, e.g. guardrail_blocked, restaurant_closed")
    message: str
    details: dict[str, Any] | None = None


class Base(BaseModel):
    ok: bool = True
    error: ErrorInfo | None = None
    notice: str | None = Field(default=None, description="Extra guidance for the assistant")


class Dish(BaseModel):
    id: str
    restaurant_id: str
    restaurant_name: str | None = None
    name: str
    description: str = ""
    category: str | None = None
    price: int = Field(description="Price in INR")
    diet: str = Field(description="veg | egg | nonveg")
    jain_friendly: bool = False
    spice_level: int = Field(description="0 (none) to 5 (very hot)")
    allergens: list[str] = []
    prep_time_min: int = 15
    rating: float | None = None
    eta_minutes: int | None = Field(default=None, description="Estimated delivery time for this dish to the user")
    safe_for_you: bool = True
    unsafe_reasons: list[str] = []
    description_flagged: bool = False


class Restaurant(BaseModel):
    id: str
    name: str
    city: str | None = None
    area: str | None = None
    cuisines: list[str] = []
    rating: float | None = None
    is_open: bool = True
    distance_km: float | None = None
    avg_prep_time_min: int = 20
    eta_minutes: int | None = Field(default=None, description="avg prep time + distance-based travel time")
    price_for_two: int | None = None
    description: str = ""
    description_flagged: bool = False
    matching_dishes: list[Dish] = []


class SearchResult(Base):
    count: int = 0
    restaurants: list[Restaurant] = []
    applied_filters: dict[str, Any] = {}


class MenuResult(Base):
    restaurant: Restaurant | None = None
    dishes: list[Dish] = []
    hidden_unsafe_count: int = Field(default=0, description="Dishes hidden because they conflict with the user's diet/allergens")


class CartItem(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    spice_level: int = 0
    diet: str = "veg"


class CartResult(Base):
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    restaurant_open: bool = True
    items: list[CartItem] = []
    item_count: int = 0
    subtotal: int = 0
    delivery_fee: int = 0
    total: int = 0
    eta_minutes: int | None = None
    budget: int | None = None
    over_budget: bool = False
    warnings: list[str] = []


class PreviewResult(Base):
    confirmation_id: str | None = Field(default=None, description="Pass to place_order. Expires; invalid if the cart changes.")
    expires_in_seconds: int | None = None
    cart: CartResult | None = None
    requires_acknowledgement: list[str] = Field(
        default=[], description="over_budget / high_value. If non-empty the user must be asked AGAIN and place_order needs acknowledge_warnings=true")
    instructions: str | None = None


class TimelineEntry(BaseModel):
    status: str
    at: float
    in_minutes: float | None = None


class Order(BaseModel):
    order_id: str
    status: str = Field(description="PLACED | ACCEPTED | PREPARING | OUT_FOR_DELIVERY | DELIVERED | CANCELLED")
    restaurant_id: str
    restaurant_name: str | None = None
    items: list[CartItem] = []
    subtotal: int = 0
    delivery_fee: int = 0
    total: int = 0
    eta_minutes: int = 0
    remaining_minutes: int | None = None
    placed_at: float = 0
    cancellable: bool = False
    timeline: list[TimelineEntry] = []


class OrderResult(Base):
    order: Order | None = None


class Usual(BaseModel):
    restaurant_id: str
    restaurant_name: str | None = None
    times_ordered: int
    items: list[CartItem] = []


class HistoryResult(Base):
    orders: list[Order] = []
    usual: Usual | None = Field(default=None, description="Most frequently ordered restaurant and its most common basket")


class Profile(BaseModel):
    id: str
    email: str | None = None
    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str = "nonveg"
    allergens: list[str] = []
    budget: int = 500


class ProfileResult(Base):
    profile: Profile | None = None


class Suggestion(BaseModel):
    dish: Dish
    reason: str


class SuggestResult(Base):
    time_of_day: str | None = None
    weather: str | None = None
    temperature_c: float | None = None
    headline: str | None = None
    suggestions: list[Suggestion] = []


class GroupMember(BaseModel):
    name: str
    items: list[CartItem] = []


class GroupResult(Base):
    code: str | None = None
    share_path: str | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    status: str | None = None
    members: list[GroupMember] = []
    total: int = 0
    skipped: list[str] = []
