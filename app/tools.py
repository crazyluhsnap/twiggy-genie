"""Single registry of tool implementations. The MCP server and the Genie agent both call these."""
from __future__ import annotations

import inspect
from typing import Any, Callable

from . import auth, cart, catalog, groups, orders, suggest
from .errors import ToolError
from .schemas import Base, ErrorInfo

REGISTRY: dict[str, Callable[..., Base]] = {
    "search_restaurants": catalog.search_restaurants,
    "get_menu": catalog.get_menu,
    "add_to_cart": cart.add_to_cart,
    "update_cart_item": cart.update_cart_item,
    "remove_from_cart": cart.remove_from_cart,
    "clear_cart": cart.clear_cart,
    "view_cart": cart.view_cart,
    "preview_order": cart.preview_order,
    "place_order": cart.place_order,
    "track_order": orders.track_order,
    "cancel_order": orders.cancel_order,
    "order_history": orders.order_history,
    "get_profile": auth.get_profile,
    "update_profile": auth.update_profile,
    "suggest_food": suggest.suggest_food,
    "create_group_order": groups.create_group_order,
    "import_group_order": groups.import_group_order,
}


def call_tool(name: str, user: dict, args: dict[str, Any] | None) -> dict[str, Any]:
    """Execute a tool for ``user`` and return a plain dict. Never raises."""
    fn = REGISTRY.get(name)
    if fn is None:
        return Base(ok=False, error=ErrorInfo(code="unknown_tool", message=f"No tool named {name}")).model_dump()
    args = dict(args or {})
    try:
        inspect.signature(fn).bind(user, **args)
    except TypeError as e:
        return Base(ok=False, error=ErrorInfo(code="invalid_arguments", message=str(e))).model_dump()
    try:
        return fn(user, **args).model_dump(mode="json")
    except ToolError as e:
        return Base(ok=False, error=ErrorInfo(code=e.code, message=e.message, details=e.details)).model_dump()
    except Exception as e:  # defensive: tools must never crash the agent loop
        return Base(ok=False, error=ErrorInfo(code="internal_error", message=f"{type(e).__name__}: {e}")).model_dump()
