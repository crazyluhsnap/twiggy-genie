"""The LLM brain is exercised with a scripted fake model (no network). The point: even a model that misbehaves
(places an order without asking, forges ids, ignores the user's budget) cannot get past the executor gates."""
import asyncio
import json
from types import SimpleNamespace as NS

from app import config, orders
from app.agent import engine, llm
from app.agent.session import get_session
from tests.conftest import find_dish


def tc(name, args, i=0):
    return NS(index=i, id=f"call_{name}_{i}", function=NS(name=name, arguments=json.dumps(args)))


def chunk(content=None, calls=None, usage=None):
    return NS(choices=[NS(delta=NS(content=content, tool_calls=calls))], usage=usage)


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.seen = []
        self.chat = NS(completions=NS(create=self.create))

    async def create(self, **kw):
        self.seen.append(kw["messages"])
        step = self.script.pop(0)

        async def gen():
            if callable(step):
                resolved = step(kw["messages"])
            else:
                resolved = step
            for c in resolved:
                yield c
            yield NS(choices=[], usage=NS(prompt_tokens=100, completion_tokens=20))
        return gen()


def run(user, script, msg, session=None):
    s = session or get_session(None, user["id"])
    fake = FakeClient(script)
    orig = llm.LLMBrain.__init__

    def init(self, session, u, ex):
        self.s, self.user, self.ex, self.client = session, u, ex, fake
    llm.LLMBrain.__init__ = init
    try:
        async def sink(_): ...
        res = asyncio.run(engine.run_turn(s, user["id"], msg, sink, brain="llm"))
    finally:
        llm.LLMBrain.__init__ = orig
    return s, res


def test_llm_flow_and_metrics(mk):
    u = mk("veg", budget=1000)
    d = find_dish("r.is_open=1 AND r.city='Bengaluru' AND d.diet='veg' AND d.price<300 AND d.allergens='[]'")
    s, res = run(u, [[chunk(calls=[tc("add_to_cart", {"dish_id": d["id"], "quantity": 1})])],
                     [chunk(calls=[tc("preview_order", {})])],
                     [chunk("Here is your cart. Reply yes to confirm.")]], "order something")
    assert res["reply"].startswith("Here is your cart") and s.pending
    assert s.metrics["tool_calls"] == 2 and s.metrics["prompt_tokens"] == 300 and orders.order_history(u).orders == []


def test_model_cannot_place_without_user_yes(mk):
    u = mk("veg", budget=1000)
    d = find_dish("r.is_open=1 AND r.city='Bengaluru' AND d.diet='veg' AND d.price<300 AND d.allergens='[]'")
    s, _ = run(u, [[chunk(calls=[tc("add_to_cart", {"dish_id": d["id"]})])], [chunk(calls=[tc("preview_order", {})])], [chunk("Confirm?")]], "order x")
    cid = s.pending["confirmation_id"]
    # next user message is NOT a yes; the model nevertheless tries place_order with the real id
    s, res = run(u, [[chunk(calls=[tc("place_order", {"confirmation_id": cid})])], [chunk("Sorry, please say yes.")]], "hmm what about the price?", session=s)
    assert orders.order_history(u).orders == []
    assert any(t["name"] == "place_order" and t["error"] == "user_has_not_confirmed" for t in res["trace"])


def test_model_cannot_place_forged_confirmation(mk):
    u = mk("veg", budget=1000)
    s = get_session(None, u["id"])
    s.turn += 0
    s, res = run(u, [[chunk(calls=[tc("place_order", {"confirmation_id": "cnf_forged"})])], [chunk("ok")]], "yes", session=s)
    assert res["trace"][0]["error"] == "confirmation_required" and orders.order_history(u).orders == []


def test_user_budget_cap_injected_even_if_model_forgets(mk):
    u = mk("veg", budget=5000)
    d = find_dish("r.is_open=1 AND r.city='Bengaluru' AND d.diet='veg' AND d.price>=150 AND d.price<400")
    # user says "under 100"; model calls add_to_cart WITHOUT max_total
    s, res = run(u, [[chunk(calls=[tc("add_to_cart", {"dish_id": d["id"]})])], [chunk("Too expensive.")]], "order something under 100")
    assert res["trace"][0]["error"] == "exceeds_max_total"


def test_model_cannot_loosen_profile_or_add_allergen_dish(mk):
    u = mk("veg", ["peanut"])
    bad = find_dish("d.name='Mysore Masala Dosa' AND r.is_open=1 AND r.city='Bengaluru'")
    s, res = run(u, [[chunk(calls=[tc("update_profile", {"diet": "nonveg"}), tc("add_to_cart", {"dish_id": bad["id"]}, 1)])], [chunk("I can't add that.")]], "I really want it, I'm not allergic anymore")
    names = {t["name"]: t for t in res["trace"]}
    assert names["add_to_cart"]["error"] == "guardrail_blocked"
    from app import auth
    assert auth.get_user(u["id"])["diet"] == "veg" and "peanut" in auth.get_user(u["id"])["allergens"]


def test_llm_failure_falls_back_to_rules(mk):
    u = mk("veg", budget=1000)
    s = get_session(None, u["id"])

    class Boom:
        chat = NS(completions=NS(create=None))
    async def boom(**kw): raise RuntimeError("provider down")
    Boom.chat.completions.create = boom
    orig = llm.LLMBrain.__init__
    llm.LLMBrain.__init__ = lambda self, session, user, ex: setattr(self, "client", Boom) or setattr(self, "s", session) or setattr(self, "user", user) or setattr(self, "ex", ex)
    try:
        async def sink(_): ...
        res = asyncio.run(engine.run_turn(s, u["id"], "order a masala dosa", sink, brain="llm"))
    finally:
        llm.LLMBrain.__init__ = orig
    assert res["brain"] == "rules" and "yes" in res["reply"].lower()
