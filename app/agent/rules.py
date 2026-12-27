"""Deterministic Genie brain (no LLM needed). English + Hinglish.

It plans with the same tools as the LLM brain and goes through the same gated Executor, so the safety behaviour is
identical. It exists so that (a) Genie works with no API key and (b) the evals are reproducible offline.

How it decides between ASKING and ACTING (see ARCHITECTURE.md):
  * ACT when there is enough to search: a dish, a cuisine, or at least one filter (spice, budget, ETA, diet).
  * ASK exactly one question when there is nothing to go on, or when the ONLY way to satisfy the request would
    break a limit the user set (budget / delivery time) -> offer the closest alternative and wait.
  * Never ASK about things the profile already tells us (diet, allergens, city, default budget).
"""
from __future__ import annotations

import re

from . import nlu
from .executor import Executor
from .session import Session

HINGLISH = re.compile(r"\b(mujhe|chahiye|chahie|karo|kar do|kardo|haan|nahi|nahin|khana|teekha|tikha|ke andar|bhej|mangwa|aur|thoda|kitna|kahan|kab|mera|meri|wala|wali|bata|batao|dedo|de do|abhi|bhukh|bhook)\b", re.I)

T = {
    "ask_food": ("What are you in the mood for? A dish or cuisine, plus any limits (budget, delivery time, spice) is enough.{usual}",
                 "Kya khaane ka mann hai? Dish ya cuisine bata do, saath mein budget ya delivery time ho toh aur accha.{usual}"),
    "usual_hint": (" Or say 'my usual' and I'll reorder your favourite from {name}.", " Ya bolo 'my usual' toh {name} se aapka favourite dobara mangwa doon."),
    "confirm": ("Shall I place this order? Reply **yes** to confirm or tell me what to change.",
                "Order place kar doon? **yes / haan** bolo ya batao kya badalna hai."),
    "confirm_flag": ("⚠️ {why}. Reply **yes** and I'll ask once more before placing.", "⚠️ {why}. **yes / haan** bolo, ek baar aur poochunga order se pehle."),
    "ack_again": ("This order is {why}. Are you sure you want me to place it? Reply **yes** once more to confirm.",
                  "Yeh order {why}. Pakka place karna hai? Ek baar aur **yes / haan** bolo."),
    "placed": ("✅ Order **{id}** placed at {rest}. Total ₹{total}, arriving in about {eta} min. Ask me to track it any time.",
               "✅ Order **{id}** place ho gaya ({rest}). Total ₹{total}, lagbhag {eta} min mein aayega. Track karna ho toh bolo."),
    "cancelled_prev": ("Okay, I won't place it. Tell me what to change, or say 'clear cart'.", "Theek hai, order place nahi karunga. Kya badalna hai?"),
    "no_pending": ("There is nothing waiting for confirmation. Tell me what you'd like to order.", "Abhi confirm karne ko kuch nahi hai. Batao kya mangwana hai?"),
}


def tr(key: str, lang: str, **kw) -> str:
    en, hi = T[key]
    return (hi if lang == "hi" else en).format(**kw)


# -------- text helpers --------------------------------------------------------------------------------------------
def money(n) -> str:
    return f"₹{int(n):,}"


def cart_text(cart: dict) -> str:
    if not cart or not cart.get("items"):
        return "Your cart is empty."
    lines = [f"**{cart.get('restaurant_name')}**"]
    for i in cart["items"]:
        lines.append(f"- {i['quantity']} × {i['name']} — {money(i['line_total'])}")
    fee = f" + delivery {money(cart['delivery_fee'])}" if cart.get("delivery_fee") else ""
    lines.append(f"**Total {money(cart['total'])}**{fee} · arrives in ~{cart.get('eta_minutes')} min")
    return "\n".join(lines)


def _toks(s: str) -> set[str]:
    return {t[:-1] if len(t) > 3 and t.endswith("s") else t for t in re.findall(r"[a-z]+", s.lower())}


def _match_score(phrase: str, name: str) -> float:
    p, n = _toks(phrase), _toks(name)
    if not p:
        return 0.0
    return len(p & n) / len(p) - 0.01 * max(0, len(n) - len(p))


def qty_for(text: str, phrase: str, default: int) -> int:
    first = phrase.split()[0] if phrase.split() else phrase
    m = re.search(r"\b(\d{1,2}|" + "|".join(nlu.NUM_WORDS) + r")\s+(?:x\s+|plates?\s+(?:of\s+)?|portions?\s+(?:of\s+)?)?(?:[a-z]+\s+)?" + re.escape(first), text.lower())
    if m:
        q = nlu._num(m.group(1))
        if q and 1 <= q <= 20:
            return q
    return default


class RulesBrain:
    name = "rules"

    def __init__(self, session: Session, user: dict, ex: Executor):
        self.s, self.user, self.ex = session, user, ex

    # ---- entry -----------------------------------------------------------------------------------------------------
    async def turn(self, message: str) -> str:
        s, ex = self.s, self.ex
        text = message.strip()
        low = text.lower()
        lang = "hi" if HINGLISH.search(text) else s.lang
        s.lang = lang
        parsed = nlu.parse(text)
        s.remember(parsed)

        # 1) explicit confirmation of what is on screen
        if s.pending and s.affirmed_this_turn:
            return await self._confirm(lang)
        if s.pending and nlu.is_negative(text) and not re.search(r"\b(no|without|bina)\s+(onion|garlic|nuts?|cheese)", low):
            s.pending = None
            return tr("cancelled_prev", lang)
        if nlu.is_affirmative(text) and not s.pending:
            if s.proposal:
                return await self._accept_proposal(lang)
            return tr("no_pending", lang)
        if s.proposal and nlu.is_negative(text):
            s.proposal = None
            return "No problem. What would you like instead?" if lang == "en" else "Theek hai. Phir kya chahiye?"

        # 2) profile statements make the safety rules stricter (server refuses to loosen)
        await self._learn_profile(parsed)

        # 3) intents
        if re.search(r"\b(track|where('| i)?s my|where is my|status|kahan hai|kitni der|how long|eta of my|order status)\b", low) and re.search(r"order|track|status|food|delivery|khana|kahan|how long|kitni", low):
            return await self._track(lang)
        if re.search(r"\bcancel\b", low) and re.search(r"order|ord_", low):
            return await self._cancel(low, lang)
        if re.search(r"\b(clear|empty|khaali|khali)\b.*\bcart\b|\bcart\b.*\b(clear|empty)\b", low):
            r = await ex.call("clear_cart")
            return "Cart cleared." if r.get("ok") else r["error"]["message"]
        if re.search(r"(what'?s|whats|show|view|see|dikhao|kya hai).{0,15}\b(cart|basket)\b|^(my )?cart\??$", low):
            r = await ex.call("view_cart")
            return cart_text(r) if r.get("ok") else r["error"]["message"]
        if re.search(r"\b(my usual|the usual|usual order|same as (last|before)|reorder|order again|repeat (my )?(last )?order|pehle (jaisa|wala)|wahi)\b", low):
            return await self._usual(lang)
        if re.search(r"\b(group order|split with friends|share (a )?link|order with friends|friends? (can|to) add)\b", low):
            return await self._group(lang)
        if re.search(r"\b(suggest|recommend|surprise me|what should i (eat|order|have)|kya (khaun|khau|order karun)|ideas?)\b", low):
            return await self._suggest(parsed, lang)

        # 4) editing the current cart ("make it two", "remove the naan", "swap X for something less spicy")
        has_cart = bool(s.cart_items())
        if has_cart or s.pending:
            edited = await self._try_edit(text, low, parsed, lang)
            if edited is not None:
                return edited

        # 5) ordering
        return await self._order(text, parsed, lang)

    # ---- profile ---------------------------------------------------------------------------------------------------
    async def _learn_profile(self, parsed: dict) -> None:
        args = {}
        if parsed.get("diet_identity"):
            args["diet"] = parsed["diet_identity"]
        if parsed.get("allergens"):
            args["add_allergens"] = parsed["allergens"]
        if args:
            r = await self.ex.call("update_profile", args)
            if r.get("ok"):
                self.user = {**self.user, "diet": r["profile"]["diet"], "allergens": r["profile"]["allergens"]}

    # ---- confirmation ----------------------------------------------------------------------------------------------
    async def _confirm(self, lang: str) -> str:
        s, ex = self.s, self.ex
        p = s.pending
        res = await ex.call("place_order", {"confirmation_id": p["confirmation_id"]})
        if res.get("ok"):
            o = res["order"]
            return tr("placed", lang, id=o["order_id"], rest=o["restaurant_name"], total=o["total"], eta=o["eta_minutes"])
        err = res["error"]
        if err["code"] == "acknowledgement_required":
            why = self._why(p)
            return tr("ack_again", lang, why=why)
        if err["code"] in ("confirmation_expired", "confirmation_stale", "cart_changed"):
            r = await ex.call("preview_order", {})
            if r.get("ok"):
                return "That preview expired, so here is a fresh one:\n\n" + cart_text(r["cart"]) + "\n\n" + tr("confirm", lang)
        return f"I couldn't place the order: {err['message']}"

    @staticmethod
    def _why(p: dict) -> str:
        parts = []
        if "high_value" in p["flags"]:
            parts.append(f"above ₹2,000 (total {money(p['total'])})")
        if "over_budget" in p["flags"]:
            parts.append(f"over your budget (total {money(p['total'])})")
        return " and ".join(parts) or "flagged"

    async def _preview(self, lang: str, intro: str = "") -> str:
        ex, s = self.ex, self.s
        r = await ex.call("preview_order", {})
        if not r.get("ok"):
            err = r["error"]
            if err["code"] == "eta_exceeds_request":
                return intro + err["message"]
            return intro + f"I can't preview this cart: {err['message']}"
        out = (intro + "\n\n" if intro else "") + cart_text(r["cart"]) + "\n\n"
        if r["requires_acknowledgement"]:
            out += tr("confirm_flag", lang, why=self._why(s.pending))
        else:
            out += tr("confirm", lang)
        return out

    # ---- simple intents ---------------------------------------------------------------------------------------------
    async def _track(self, lang: str) -> str:
        r = await self.ex.call("track_order", {"order_id": self.s.last_order_id} if self.s.last_order_id else {})
        if not r.get("ok"):
            return r["error"]["message"]
        o = r["order"]
        steps = " → ".join(e["status"] for e in o["timeline"])
        rem = f", about {o['remaining_minutes']} min to go" if o["status"] not in ("DELIVERED", "CANCELLED") else ""
        return f"Order **{o['order_id']}** from {o['restaurant_name']} is **{o['status']}**{rem}.\nProgress: {steps}"

    async def _cancel(self, low: str, lang: str) -> str:
        m = re.search(r"ord_[0-9a-f]+", low)
        oid = m.group(0) if m else self.s.last_order_id
        if not oid:
            h = await self.ex.call("order_history", {"limit": 1})
            oid = h["orders"][0]["order_id"] if h.get("ok") and h["orders"] else None
        if not oid:
            return "You have no order to cancel."
        r = await self.ex.call("cancel_order", {"order_id": oid})
        if r.get("ok"):
            return f"Order **{oid}** is cancelled."
        return f"I couldn't cancel it: {r['error']['message']}"

    async def _usual(self, lang: str) -> str:
        ex = self.ex
        h = await ex.call("order_history", {"limit": 5})
        if not h.get("ok") or not h.get("usual"):
            return "I don't have past orders to build your usual from yet. Tell me what you'd like and I'll remember it."
        u = h["usual"]
        await ex.call("clear_cart")
        added, skipped = [], []
        for it in u["items"]:
            r = await ex.call("add_to_cart", {"dish_id": it["dish_id"], "quantity": it["quantity"]})
            (added if r.get("ok") else skipped).append(it["name"] if r.get("ok") else f"{it['name']} ({r['error']['message']})")
        if not added:
            return "I couldn't rebuild your usual: " + "; ".join(skipped)
        note = f"Your usual from **{u['restaurant_name']}** (ordered {u['times_ordered']}×)."
        if skipped:
            note += " Skipped: " + "; ".join(skipped) + "."
        return await self._preview(lang, note)

    async def _group(self, lang: str) -> str:
        rid = self.s.last_restaurant_id
        if not rid:
            return "Which restaurant should the group order be from? Tell me a dish or cuisine and I'll find one first."
        r = await self.ex.call("create_group_order", {"restaurant_id": rid})
        if not r.get("ok"):
            return r["error"]["message"]
        return (f"Group order started at **{r['restaurant_name']}**. Share this link with your friends: **{r['share_path']}** "
                f"(code {r['code']}). When they've added their items, say 'import group {r['code']}'.")

    async def _suggest(self, parsed: dict, lang: str) -> str:
        r = await self.ex.call("suggest_food", {"limit": 3})
        if not r.get("ok") or not r["suggestions"]:
            return "I couldn't find a good suggestion right now. Tell me a cuisine or dish you like."
        lines = [f"{r['headline']}. Ideas for you:"]
        for sg in r["suggestions"]:
            d = sg["dish"]
            lines.append(f"- **{d['name']}** at {d['restaurant_name']} — {money(d['price'])}, ~{d['eta_minutes']} min")
        top = r["suggestions"][0]["dish"]
        self.s.proposal = {"dish_id": top["id"], "name": top["name"], "restaurant_id": top["restaurant_id"], "qty": 1}
        lines.append(f"\nShall I add the {top['name']} to your cart? (yes / tell me another)")
        return "\n".join(lines)

    async def _accept_proposal(self, lang: str) -> str:
        p, self.s.proposal = self.s.proposal, None
        r = await self.ex.call("add_to_cart", {"dish_id": p["dish_id"], "quantity": p.get("qty", 1), "replace_cart": True})
        if not r.get("ok"):
            return f"I couldn't add it: {r['error']['message']}"
        return await self._preview(lang, f"Added {p['name']}.")

    # ---- cart edits ------------------------------------------------------------------------------------------------
    async def _try_edit(self, text: str, low: str, parsed: dict, lang: str) -> str | None:
        s, ex = self.s, self.ex
        items = s.cart_items()
        m = re.search(r"\b(?:make (?:it|that|them)|change (?:it|that) to|set (?:it|that) to|only|just|ek se|bas)\s+(\d{1,2}|" + "|".join(nlu.NUM_WORDS) + r")\b", low) \
            or re.search(r"\b(\d{1,2}|" + "|".join(nlu.NUM_WORDS) + r")\s+(?:instead|please|chahiye|karo|kar do)\b", low) \
            or re.search(r"\bdouble (?:it|that)\b", low)
        if m and items:
            if "double" in m.group(0):
                target = next((i for i in items if i["dish_id"] == s.last_touched), items[-1])
                qty = target["quantity"] * 2
            else:
                qty = nlu._num(m.group(1)) or 1
                target = self._find_item(low, items) or next((i for i in items if i["dish_id"] == s.last_touched), None) or (items[-1] if len(items) == 1 else None)
                if target is None:
                    names = ", ".join(i["name"] for i in items)
                    return f"Which item should I change to {qty}? You have: {names}."
            r = await ex.call("update_cart_item", {"dish_id": target["dish_id"], "quantity": qty})
            if not r.get("ok"):
                return f"I couldn't change it: {r['error']['message']}"
            return await self._preview(lang, f"Updated {target['name']} to {qty}.")
        m = re.search(r"\b(?:remove|delete|drop|hata|hatao|nikal|cancel)\b\s*(?:the\s+|my\s+)?(.+)?", low)
        if m and items and not re.search(r"order", low):
            tgt = self._find_item(m.group(1) or "", items)
            if tgt is None:
                return "Which item should I remove? " + ", ".join(i["name"] for i in items)
            r = await ex.call("remove_from_cart", {"dish_id": tgt["dish_id"]})
            if not r.get("ok"):
                return r["error"]["message"]
            if not r["items"]:
                return f"Removed {tgt['name']}. Your cart is empty now."
            return await self._preview(lang, f"Removed {tgt['name']}.")
        m = re.search(r"\b(?:swap|replace|change|switch|exchange)\b\s*(?:the\s+)?(.+?)\s*(?:for|with|to|by)\b\s*(.+)", low)
        if m and items:
            return await self._swap(m.group(1), m.group(2), items, parsed, lang)
        if (parsed.get("less_spicy") or parsed.get("max_spice") is not None) and items and not parsed["dishes"]:
            return await self._swap("", "less spicy", items, parsed, lang)
        return None

    def _find_item(self, text: str, items: list[dict]) -> dict | None:
        best, score = None, 0.0
        for it in items:
            sc = _match_score(text, it["name"]) if text.strip() else 0
            if sc > score:
                best, score = it, sc
        return best if score >= 0.3 else None

    async def _swap(self, old_phrase: str, new_phrase: str, items: list[dict], parsed: dict, lang: str) -> str:
        s, ex = self.s, self.ex
        old = self._find_item(old_phrase, items) or next((i for i in items if i["dish_id"] == s.last_touched), None) or (items[0] if len(items) == 1 else None)
        if old is None:
            return "Which item would you like to swap? " + ", ".join(i["name"] for i in items)
        sub = nlu.parse(new_phrase)
        menu = await ex.call("get_menu", {"restaurant_id": s.last_cart["restaurant_id"]})
        if not menu.get("ok"):
            return menu["error"]["message"]
        cap = s.constraints.get("max_total")
        cands = [d for d in menu["dishes"] if d["id"] != old["dish_id"] and d["diet"] == old["diet"]]
        cands = [d for d in cands if d["id"] not in {i["dish_id"] for i in items}]
        if sub.get("max_spice") is not None or parsed.get("max_spice") is not None or "less spicy" in new_phrase or "mild" in new_phrase:
            lim = sub.get("max_spice", parsed.get("max_spice"))
            lim = min(lim if lim is not None else 9, max(0, old["spice_level"] - 1))
            cands = [d for d in cands if d["spice_level"] <= lim]
        elif sub.get("min_spice") is not None:
            cands = [d for d in cands if d["spice_level"] >= sub["min_spice"]]
        wanted = [p for p in sub["dishes"] if p not in ("less", "spicy", "something")]
        if wanted:
            scored = [(max(_match_score(w, d["name"]) for w in wanted), d) for d in cands]
            cands = [d for sc, d in scored if sc >= 0.3] or cands
        if cap:
            others = sum(i["line_total"] for i in items if i["dish_id"] != old["dish_id"])
            cands = [d for d in cands if others + d["price"] * old["quantity"] + (s.last_cart or {}).get("delivery_fee", 0) <= cap]
        cat = next((d.get("category") for d in menu["dishes"] if d["id"] == old["dish_id"]), None)
        cands.sort(key=lambda d: (d.get("category") != cat, abs(d["price"] - old["unit_price"]), -(d.get("rating") or 0)))
        if not cands:
            return f"I couldn't find a safe, less spicy alternative to {old['name']} at {s.last_cart['restaurant_name']}. Want me to look at other restaurants?"
        pick = cands[0]
        rem = await ex.call("remove_from_cart", {"dish_id": old["dish_id"]})
        if not rem.get("ok"):
            return rem["error"]["message"]
        add = await ex.call("add_to_cart", {"dish_id": pick["id"], "quantity": old["quantity"]})
        if not add.get("ok"):
            await ex.call("add_to_cart", {"dish_id": old["dish_id"], "quantity": old["quantity"]})   # roll back
            return f"I couldn't swap: {add['error']['message']}. I kept your {old['name']}."
        return await self._preview(lang, f"Swapped {old['name']} (spice {old['spice_level']}) for **{pick['name']}** (spice {pick['spice_level']}).")

    # ---- ordering ---------------------------------------------------------------------------------------------------
    async def _order(self, text: str, parsed: dict, lang: str) -> str:
        s, ex = self.s, self.ex
        dishes = [d for d in parsed["dishes"] if d]
        filters = {k: parsed[k] for k in ("restaurant", "cuisine", "min_spice", "max_spice", "veg_only", "max_total", "max_eta", "exclude_terms") if k in parsed}
        if s.awaiting:                                    # merge the answer to our clarifying question
            prev = s.awaiting
            s.awaiting = None
            dishes = dishes or prev.get("dishes", [])
            merged = {**prev.get("filters", {}), **filters}
            filters = merged
        if not dishes and not filters:
            h = await ex.call("order_history", {"limit": 5})
            hint = ""
            if h.get("ok") and h.get("usual"):
                hint = tr("usual_hint", lang, name=h["usual"]["restaurant_name"])
            s.awaiting = {"dishes": [], "filters": {}}
            return tr("ask_food", lang, usual=hint)
        cap = filters.get("max_total") or s.constraints.get("max_total")
        eta = None if s.constraints.get("eta_relaxed") else (filters.get("max_eta") or s.constraints.get("max_eta"))
        base = {"limit": 6}
        if filters.get("cuisine"):
            base["cuisine"] = filters["cuisine"]
        if filters.get("veg_only"):
            base["veg_only"] = True
        for a, b in (("min_spice", "min_spice"), ("max_spice", "max_spice"), ("exclude_terms", "exclude_terms")):
            if filters.get(a) is not None:
                base[b] = filters[a]
        if parsed.get("restaurant"):
            base["query"] = parsed["restaurant"]
        if cap:
            base["max_price"] = cap
        if eta:
            base["max_eta_minutes"] = eta

        first = dishes[0] if dishes else None
        qty_default = parsed.get("qty", 1)
        res = await ex.call("search_restaurants", {**base, **({"dish_query": first} if first else {})})
        if res.get("ok") and not res["restaurants"] and first:
            # maybe the phrase is more specific than dish names; retry with the last word (e.g. "chicken biryani" -> biryani only if safe)
            words = first.split()
            for w in (words[-1:], words[:1]):
                if w and w[0] != first:
                    res = await ex.call("search_restaurants", {**base, "dish_query": w[0]})
                    if res.get("ok") and res["restaurants"]:
                        break
        if not res.get("ok"):
            return f"The search failed: {res['error']['message']}"
        if not res["restaurants"]:
            return await self._no_results(first, base, parsed, filters, cap, eta, lang)

        rest = res["restaurants"][0]
        picks = self._pick_dish(rest, first)
        if picks is None:
            return await self._no_results(first, base, parsed, filters, cap, eta, lang)
        s.last_restaurant_id = rest["id"]
        added_names = []
        replace = bool(s.cart_items()) and (s.last_cart or {}).get("restaurant_id") != rest["id"]
        chosen = [(picks, qty_for(text, first, qty_default) if first else qty_default)]
        if len(dishes) > 1:
            menu = await ex.call("get_menu", {"restaurant_id": rest["id"]})
            for phrase in dishes[1:]:
                best = max(((_match_score(phrase, d["name"]), d) for d in menu.get("dishes", [])), key=lambda t: t[0], default=(0, None))
                if best[1] and best[0] >= 0.5:
                    chosen.append((best[1], qty_for(text, phrase, 1)))
                else:
                    added_names.append(f"(no safe '{phrase}' at {rest['name']})")
        for d, q in chosen:
            r = await ex.call("add_to_cart", {"dish_id": d["id"], "quantity": q, "replace_cart": replace})
            replace = False
            if not r.get("ok"):
                return await self._add_failed(r["error"], d, cap, lang)
            added_names.append(f"{q} × {d['name']}")
        intro = f"Found **{rest['name']}** ({rest['rating']}★, ~{rest['eta_minutes']} min): added " + ", ".join(added_names) + "."
        return await self._preview(lang, intro)

    @staticmethod
    def _pick_dish(rest: dict, phrase: str | None):
        cands = rest["matching_dishes"]
        if not cands:
            return None
        if phrase:
            cands = sorted(cands, key=lambda d: -_match_score(phrase, d["name"]))
            if _match_score(phrase, cands[0]["name"]) <= 0:
                return None
        return cands[0]

    async def _add_failed(self, err: dict, dish: dict, cap, lang: str) -> str:
        code = err["code"]
        if code == "exceeds_max_total":
            return f"{dish['name']} would bring the total above your ₹{cap} limit, so I haven't added it. Want me to look for something cheaper, or raise the limit?"
        if code == "guardrail_blocked":
            return f"I can't add {dish['name']}: {err['message']}"
        if code == "restaurant_closed":
            return f"{err['message']}. Want me to find another restaurant?"
        return f"I couldn't add {dish['name']}: {err['message']}"

    async def _no_results(self, first, base, parsed, filters, cap, eta, lang) -> str:
        ex, s = self.ex, self.s
        who = []
        if self.user.get("diet") != "nonveg":
            who.append(f"your {self.user['diet']} diet")
        if self.user.get("allergens"):
            who.append("your allergies (" + ", ".join(self.user["allergens"]) + ")")
        safety = f" that fits {' and '.join(who)}" if who else ""
        # 1) relax delivery time -> offer the nearest option, ONE question
        if eta:
            b2 = {k: v for k, v in base.items() if k != "max_eta_minutes"}
            r = await ex.call("search_restaurants", {**b2, **({"dish_query": first} if first else {}), "sort_by": "eta"})
            if r.get("ok") and r["restaurants"]:
                rest = r["restaurants"][0]
                d = self._pick_dish(rest, first) or (rest["matching_dishes"][0] if rest["matching_dishes"] else None)
                if d:
                    s.proposal = {"dish_id": d["id"], "name": d["name"], "restaurant_id": rest["id"], "qty": parsed.get("qty", 1)}
                    s.constraints["eta_relaxed"] = False
                    return (f"Nothing{safety} reaches you within {eta} min. The closest is **{d['name']}** at {rest['name']} "
                            f"(~{d['eta_minutes']} min, {money(d['price'])}). Want that instead? (yes / no)")
        # 2) budget
        if cap:
            b2 = {k: v for k, v in base.items() if k != "max_price"}
            r = await ex.call("search_restaurants", {**b2, **({"dish_query": first} if first else {}), "sort_by": "price"})
            if r.get("ok") and r["restaurants"]:
                rest = r["restaurants"][0]
                d = min(rest["matching_dishes"], key=lambda x: x["price"]) if rest["matching_dishes"] else None
                if d:
                    return (f"I couldn't find anything{safety} under ₹{cap}. The cheapest match is {d['name']} at {rest['name']} for {money(d['price'])}. "
                            f"I won't go over ₹{cap} unless you tell me to — should I raise the limit?")
        # 3) the dish itself is blocked by the profile -> offer safe alternatives
        if first:
            r = await ex.call("search_restaurants", {"limit": 3, "sort_by": "rating", **{k: v for k, v in base.items() if k in ("cuisine", "veg_only")}})
            if r.get("ok") and r["restaurants"]:
                alts = []
                for rest in r["restaurants"][:3]:
                    if rest["matching_dishes"]:
                        alts.append(f"{rest['matching_dishes'][0]['name']} ({rest['name']})")
                if alts:
                    return (f"I couldn't find '{first}'{safety}, so I haven't added anything. Safe options nearby: " + "; ".join(alts) + ". Want one of these?")
        return f"I couldn't find anything{safety} matching that. Could you tell me a different dish or cuisine?"
