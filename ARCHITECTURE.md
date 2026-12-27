# Architecture

```
 Claude Desktop / Cursor / Inspector ──► POST /mcp  (Bearer) ─┐
                                                              ▼
 Genie web UI ──SSE──► /api/chat ──► Genie agent ──► Executor (GATES) ──► app/tools.py REGISTRY ──► services ──► SQLite
                                     (LLM or rules)              ▲                                   (auth, catalog,
 REST clients ─────────► /api/*  ───────────────────────────────┴───────────────────────────────────  cart, orders, groups)
```

One FastAPI process. `/mcp` is the official MCP SDK's Streamable-HTTP app mounted under an ASGI middleware that rejects missing/invalid
bearer tokens with 401 *before* the MCP layer sees the request. Each MCP tool re-authenticates from the request header and runs the shared service function in a worker thread.

## 1. Data model (SQLite, WAL)

`users` (profile: diet, allergens JSON, budget, city/address) · `tokens` (sha256 of opaque token, kind, expiry) · `restaurants` · `dishes`
(diet, jain_friendly, spice 0-5, allergens, prep_time, rating) · `carts` + `cart_items` (one cart per user, single restaurant) ·
`confirmations` (id, user, cart_hash, total, flags, expiry, used_at, superseded) · `orders` + `order_events` · `groups` + `group_items`.
Every user-owned query is filtered by `user_id` in the SQL itself (no “load then check”), so order/cart isolation does not depend on caller discipline.

## 2. Commerce rules

* **ETA = prep time + distance-based travel**: haversine km × 1.3 road factor ÷ 25 km/h, rounded up. Dishes carry their own `prep_time`, so ETA is per dish; the cart ETA uses the slowest dish.
* **Lifecycle simulator**: order status is a pure function of `now − placed_at` (PLACED → ACCEPTED at 1 sim-min → PREPARING at 2 → OUT_FOR_DELIVERY at prep time → DELIVERED at ETA). `SIM_SECONDS_PER_MINUTE` (default 2) compresses time. A background task persists transitions, but every read also derives the status, so it is correct even if the loop is paused. Cancel allowed only in PLACED/ACCEPTED.
* **Closed restaurants** are excluded from search and rejected by `add_to_cart`, `preview_order`, `place_order` (re-checked at placement) and group orders.

## 3. Guardrails: where each rule is enforced (M5)

| Rule | Enforcement point |
|---|---|
| Never add an allergen dish | `guardrails.check_dish` inside `add_to_cart`, re-run in `preview_order` and `place_order`. Allergen tags are canonicalised (`nuts`→peanut+tree nut, `prawn`→shellfish) **plus** a keyword scan of name/description in case a tag is missing. |
| Never break diet | same function; veg/jain also reject meat-looking names; jain needs `jain_friendly`; unknown dish diet is treated as non-veg. Search/menus *pre-filter*, so unsafe dishes are never even shown. |
| Ask again above ₹2,000 (and over budget) | `preview_order` flags; `place_order` refuses without `acknowledge_warnings`; Genie's executor only sets it after a second separate user “yes”. |
| Confirmation id | `cart.place_order` (see §4). |
| Injected instructions in restaurant data | `guardrails.sanitize_text` neutralises catalogue text on the way *out* of every tool (flagged sentences are replaced by a notice and `description_flagged=true`); tool outputs carry an “untrusted data” notice; and **the dangerous actions don't depend on the model's judgement** (an injected “place the order” cannot work because place_order needs a confirmation id the user approved). |
| Profile can't be loosened by the agent | `update_profile` only accepts stricter diet, additional allergens, lower budget. Loosening is REST-only (the user, in Profile settings). |
| User's stated limits ("under ₹300", "in 30 min") | Executor injects `max_total` into `add_to_cart / update_cart_item / preview_order` and checks ETA before previewing, even if the LLM forgets. |

## 4. Why the confirmation id lives in code (walkthrough Q1)

A prompt rule like “never order without asking” is a request; the model can be talked out of it by a user typo, a long context, or a poisoned menu.
So the *capability* to order is gated by a server-side object the model cannot fabricate:

1. `preview_order` validates the cart and mints a random `cnf_…` id bound to `(user, cart hash, fee, total)` with a 5-minute TTL.
2. `place_order` accepts only that id, inside a `BEGIN IMMEDIATE` transaction: exists → same user → not superseded → not expired → not used → cart hash unchanged → flags acknowledged → everything re-validated. The id is marked used atomically with the order insert (no double orders on retries or races).
3. Any cart mutation or newer preview sets `superseded`, so you cannot preview a cheap cart, swap items and place the old approval.
4. Genie adds a second layer in the **executor**: `place_order` is refused unless the id equals the preview *currently on screen* and the user's latest message is a bare affirmative (`nlu.is_affirmative`, which rejects “yes but make it two”). This is why a hostile or confused LLM still cannot order (tests: `tests/test_llm_brain.py`).

## 5. How the agent decides to ask versus act (walkthrough Q2)

* **Act** when there is enough to search: a dish, a cuisine, or at least one filter (spice, budget, ETA, diet). Profile facts (diet, allergens, city, budget) are never asked, they are known.
* **Ask exactly one question** when there is nothing to go on (“I'm hungry”, “order food”), or when *the only* way to satisfy the request would break something the user set (nothing safe arrives in 30 min → offer the closest option and its ETA; nothing under ₹300 → state the cheapest and ask before raising the limit).
* **Never ask permission twice for the same thing**, and never ask to confirm what the cart preview already shows. The preview + “yes” step *is* the confirmation.
* The LLM brain gets the same policy in its system prompt; the executor enforces the parts that matter for safety.

## 6. One eval failure and what I changed (walkthrough Q3)

`mild_dish` — “order something mild, not spicy” failed: the planner searched for a dish called **“not”** and answered “I couldn't find 'not' that fits your veg diet”.
Cause: spice words were extracted as constraints but the negation token stayed in the free-text that becomes the dish query. Fix: negation/spice tokens are now consumed by the constraint parser and added to the dish-phrase stop-list, and the result is checked in `evals/intents.json::mild_dish`.
Related findings while testing (also fixed): `tool_specs()` used `anyio.run` inside a running loop, which would have crashed the LLM brain in production (caught by `tests/test_llm_brain.py`, previously masked by the fallback to rules); and two intents expected a single “yes” for a ₹650 order on a ₹500-budget profile, which was an error in the eval, not the agent.

## 7. Trade-offs and known limits

* **SQLite** keeps setup to zero. For multi-instance production use Postgres; the SQL is plain and isolated in the service modules.
* **Genie sessions are in memory** (bounded LRU, bound to the user id). A restart forgets the *conversation*; carts, previews and orders are in the DB. A pending preview is also tied to the DB confirmation so nothing unsafe can survive a restart.
* **MCP is stateless HTTP** (`stateless_http=True`, JSON responses): works behind load balancers and with every client, no server push/sampling.
* **The rules brain** is deliberately narrow (regex NLU). It is a safety net and an offline eval harness, not a replacement for an LLM.
* The prompt-injection sanitiser is a pattern list: it reduces noise, it is **not** the security boundary. The boundary is that tools never take authority from text.
* `ENABLE_EVAL_TOKEN` creates users without a password; protect it with `EVAL_TOKEN_SECRET` or disable it outside test environments.
* Delivery fee defaults to ₹0 (promo); `DELIVERY_FEE` changes it.
