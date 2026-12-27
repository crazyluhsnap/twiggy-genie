"""Tool execution for the agent, with the safety GATES that must hold whatever the LLM (or the rules) decide.

Gates (all enforced here, in code):
  * place_order only with the confirmation_id of the preview currently shown, and only in a turn where the user's
    message was a bare "yes".
  * flagged orders (over budget / above INR 2,000) need a SECOND, separate yes before place_order is allowed to
    carry acknowledge_warnings=true.
  * user-stated hard limits (budget, delivery time) are injected into add/update/preview even if the model forgets.
  * after update_profile the next call uses the fresh profile.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Awaitable, Callable

from .. import auth, config, tools
from .session import Session

Emit = Callable[[dict], Awaitable[None]]
CART_TOOLS = {"add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart", "view_cart", "import_group_order"}
CART_MUTATING = {"add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart", "import_group_order"}


class LocalBackend:
    """Calls the tool implementations in-process (identical code path to the MCP server)."""

    def __init__(self, user_id: str):
        self.user_id = user_id

    async def call(self, name: str, args: dict) -> dict:
        def run():
            user = auth.get_user(self.user_id)           # always the freshest profile
            return tools.call_tool(name, user, args)
        return await asyncio.to_thread(run)


class McpHttpBackend:
    """Calls the tools through the real MCP endpoint over HTTP (set GENIE_USE_MCP_HTTP=1)."""

    def __init__(self, user_id: str):
        self.token = auth.issue_token(user_id, "genie", ttl=3600)

    async def call(self, name: str, args: dict) -> dict:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        async with streamablehttp_client(config.MCP_INTERNAL_URL, headers={"Authorization": f"Bearer {self.token}"}) as (r, w, _):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                res = await sess.call_tool(name, args)
        if getattr(res, "structuredContent", None):
            return res.structuredContent
        text = "".join(getattr(c, "text", "") for c in res.content)
        try:
            return json.loads(text)
        except Exception:
            return {"ok": False, "error": {"code": "mcp_error", "message": text[:300]}}


def make_backend(user_id: str):
    return McpHttpBackend(user_id) if config.GENIE_USE_MCP_HTTP else LocalBackend(user_id)


def _gate_error(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "details": {"blocked_by": "genie_gate"}}}


def summarize(name: str, res: dict) -> str:
    if not res.get("ok", True):
        return res["error"]["message"]
    if name == "search_restaurants":
        return f"{res.get('count', 0)} restaurants"
    if name == "get_menu":
        return f"{len(res.get('dishes', []))} dishes ({res.get('hidden_unsafe_count', 0)} hidden as unsafe)"
    if name in CART_TOOLS:
        return f"{res.get('item_count', 0)} items, ₹{res.get('total', 0)}"
    if name == "preview_order":
        return f"confirmation {res.get('confirmation_id')} for ₹{(res.get('cart') or {}).get('total')}"
    if name in ("place_order", "track_order", "cancel_order"):
        o = res.get("order") or {}
        return f"order {o.get('order_id')} {o.get('status')}"
    if name == "suggest_food":
        return f"{len(res.get('suggestions', []))} ideas"
    return "ok"


class Executor:
    def __init__(self, session: Session, user_id: str, emit: Emit, backend=None):
        self.s = session
        self.user_id = user_id
        self.emit = emit
        self.backend = backend or make_backend(user_id)
        self.trace: list[dict] = []

    async def call(self, name: str, args: dict | None = None) -> dict:
        s = self.s
        args = dict(args or {})
        cid = uuid.uuid4().hex[:8]
        await self.emit({"type": "tool_call", "id": cid, "name": name, "args": args})
        t0 = time.perf_counter()
        blocked = await self._gate(name, args)
        if blocked is not None:
            res = blocked
        else:
            res = await self.backend.call(name, args)
            await self._after(name, args, res)
        ms = int((time.perf_counter() - t0) * 1000)
        s.metrics["tool_calls"] += 1
        self.trace.append({"name": name, "args": args, "ok": res.get("ok", True), "error": (res.get("error") or {}).get("code"), "ms": ms})
        text = json.dumps(res, ensure_ascii=False)
        await self.emit({"type": "tool_result", "id": cid, "name": name, "ok": res.get("ok", True), "ms": ms,
                         "summary": summarize(name, res), "result": json.loads(text) if len(text) < 6000 else {"truncated": True}})
        return res

    # ---- gates -----------------------------------------------------------------------------------------
    async def _gate(self, name: str, args: dict) -> dict | None:
        s = self.s
        cap = s.constraints.get("max_total")
        if cap and name in ("add_to_cart", "update_cart_item", "preview_order"):
            cur = args.get("max_total")
            try:
                args["max_total"] = min(int(cur), int(cap)) if cur is not None else int(cap)
            except (TypeError, ValueError):
                args["max_total"] = int(cap)
        if name == "preview_order" and s.constraints.get("max_eta") and not s.constraints.get("eta_relaxed"):
            view = await self.backend.call("view_cart", {})
            eta = view.get("eta_minutes")
            if eta and eta > s.constraints["max_eta"]:
                return _gate_error("eta_exceeds_request",
                                   f"This cart arrives in ~{eta} min but the user asked for {s.constraints['max_eta']} min or less. "
                                   "Tell the user and ask whether a longer wait is OK, or pick faster dishes.")
        if name == "place_order":
            p = s.pending
            if not p or args.get("confirmation_id") != p["confirmation_id"]:
                return _gate_error("confirmation_required",
                                   "Call preview_order, show the cart to the user and wait for their explicit yes before place_order.")
            if not s.affirmed_this_turn:
                return _gate_error("user_has_not_confirmed",
                                   "The user's latest message is not a plain yes. Show the cart preview and ask them to confirm.")
            if p["flags"]:
                if p.get("ack_asked_turn") is None or p["ack_asked_turn"] >= s.turn:
                    p["ack_asked_turn"] = s.turn
                    return _gate_error("acknowledgement_required",
                                       f"This order is flagged {p['flags']} (total ₹{p['total']}). Ask the user AGAIN, explicitly, whether to place it; "
                                       "only a second separate yes will release it.")
                args["acknowledge_warnings"] = True
            else:
                args["acknowledge_warnings"] = False
        return None

    async def _after(self, name: str, args: dict, res: dict) -> None:
        s = self.s
        if name in CART_TOOLS and res.get("ok"):
            s.last_cart = res
            if name in CART_MUTATING:
                s.pending = None                      # any cart change voids the previous preview
            if res.get("restaurant_id"):
                s.last_restaurant_id = res["restaurant_id"]
            if name == "add_to_cart" and args.get("dish_id"):
                s.last_touched = args["dish_id"]
            elif name == "update_cart_item" and args.get("dish_id"):
                s.last_touched = args["dish_id"] if args.get("quantity") else None
            await self.emit({"type": "cart", "cart": res})
        elif name == "preview_order" and res.get("ok"):
            s.pending = {"confirmation_id": res["confirmation_id"], "total": (res.get("cart") or {}).get("total"),
                         "flags": res.get("requires_acknowledgement") or [], "ack_asked_turn": None, "turn": s.turn}
            s.last_cart = res.get("cart")
            await self.emit({"type": "cart", "cart": res.get("cart")})
            await self.emit({"type": "confirmation", "confirmation_id": res["confirmation_id"], "total": s.pending["total"],
                             "flags": s.pending["flags"], "expires_in_seconds": res.get("expires_in_seconds")})
        elif name == "place_order" and res.get("ok"):
            o = res["order"]
            s.last_order_id = o["order_id"]
            s.reset_order_state()
            s.last_cart = {"items": [], "total": 0, "item_count": 0}
            await self.emit({"type": "cart", "cart": s.last_cart})
            await self.emit({"type": "order", "order": o})
        elif name == "track_order" and res.get("ok"):
            s.last_order_id = res["order"]["order_id"]
            await self.emit({"type": "order", "order": res["order"]})
        elif name == "cancel_order" and res.get("ok"):
            await self.emit({"type": "order", "order": res["order"]})
        elif name == "place_order" and not res.get("ok"):
            code = (res.get("error") or {}).get("code")
            if code in ("confirmation_expired", "confirmation_stale", "cart_changed", "confirmation_used"):
                s.pending = None
