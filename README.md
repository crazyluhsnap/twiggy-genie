# Twiggy Genie: order food from any AI assistant, over MCP

Three pieces in one repo (one process, one `uvicorn` command):

| Piece | Where | What |
|---|---|---|
| **Twiggy Commerce API** | `app/api.py`, `app/catalog.py`, `app/cart.py`, `app/orders.py` | auth, profiles, search/menus, carts, orders, lifecycle simulator (REST at `/api/*`, Swagger at `/docs`) |
| **Twiggy MCP server** | `app/mcp_server.py` → **`/mcp`** | remote Streamable-HTTP MCP, bearer token per user, typed input *and* output schemas |
| **Genie web agent** | `app/agent/*`, `web/index.html` → **`/`** | streaming chat, visible tool calls, live cart panel, live order tracking |

Genie and external MCP clients (Claude Desktop, Cursor, MCP Inspector) execute **the same tool code** (`app/tools.py`).
Safety rules (allergens, diet, budget, confirmation id, prompt injection) are enforced **in code**, not in prompts.

---------------------------------------------------------------------------------------------------------------------------

## 1. Run it locally (2 minutes)

```bash
python -m venv .venv && source .venv/bin/activate        # Python 3.11+
pip install -r requirements.txt
cp .env.example .env                                      # optional: add an LLM key (see §4)
uvicorn app.asgi:app --port 8000
```

Open <http://localhost:8000>, sign up (diet, allergens, budget, city), and chat. First start creates `twiggy.db` and seeds
120 restaurants / 3,012 dishes automatically.

Docker: `docker build -t twiggy . && docker run -p 8000:8000 -v twiggy-data:/data twiggy`

## 2. Get an MCP bearer token

Any of these:

```bash
# (a) the contract used by the organiser's tests: creates a FRESH user with that profile
curl -s -X POST http://localhost:8000/api/eval/token -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"tw_..."}      (use as:  Authorization: Bearer tw_...)

# (b) sign up / log in via REST and use the returned token
curl -s -X POST http://localhost:8000/api/auth/signup -H 'content-type: application/json' \
  -d '{"email":"me@example.com","password":"supersecret1","diet":"jain","allergens":["dairy"],"city":"Pune","budget":400}'

# (c) in the web app: Profile → "Your MCP bearer token"
```

`diet` ∈ `veg | jain | eggetarian | nonveg`. Tokens are random 256-bit strings, stored only as SHA-256 hashes, with expiry.

## 3. Connect a real MCP client

Endpoint: `https://<your-host>/mcp` (Streamable HTTP, stateless). Header: `Authorization: Bearer <token>`.

* **MCP Inspector**: `npx @modelcontextprotocol/inspector` → Transport *Streamable HTTP*, URL `http://localhost:8000/mcp`,
  *Authentication → Bearer token*. Click **List Tools**.
* **Cursor**: put `docs/cursor_mcp.json` into `~/.cursor/mcp.json` (fill in host and token).
* **Claude Desktop**: edit `claude_desktop_config.json` using `docs/claude_desktop_config.json`
  (uses the `mcp-remote` bridge so a static bearer header can be sent; Settings → Developer → Edit Config; restart Claude).
* **Python**: `python scripts/mcp_client_demo.py http://localhost:8000` (mints a token, lists tools, runs a search).
* **Claude Code**: `claude mcp add --transport http twiggy http://localhost:8000/mcp --header "Authorization: Bearer <token>"`

### Tools

Required: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
Extras: `update_cart_item`, `remove_from_cart`, `clear_cart`, `order_history` (G2 "your usual"), `get_profile`,
`update_profile` (can only make rules *stricter*), `suggest_food` (time of day + weather), `create_group_order`, `import_group_order`.
Every tool has a JSON input schema and a Pydantic-generated **output schema** (`structuredContent`); failures return
`ok:false` with a machine-readable `error.code` instead of crashing.

### The confirmation flow (M3)

```
add_to_cart ... → preview_order → {confirmation_id, cart, requires_acknowledgement[]}
                              (show cart, wait for user "yes")
                → place_order(confirmation_id)  ✔ only if: id exists, belongs to this user, unexpired (5 min),
                                                 unused, cart unchanged since the preview, restaurant open,
                                                 every dish still safe for the user
```
Any cart change, a newer preview, expiry or reuse invalidates the id. Totals above ₹2,000 or above the user's default budget
are **flagged**: `place_order` then also needs `acknowledge_warnings=true`, which Genie only sends after a *second, separate* yes.

## 4. LLM configuration (optional)

Genie works with **no key** using a deterministic built-in planner (English + Hinglish). To use a real model set any
OpenAI-compatible endpoint in `.env`:

```
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/   # Gemini (also Groq, OpenRouter, OpenAI, Ollama)
LLM_API_KEY=...
LLM_MODEL=gemini-2.0-flash
```
`GENIE_BRAIN=auto|rules|llm`. If the model call fails Genie falls back to the planner mid-turn. `GENIE_USE_MCP_HTTP=1` makes Genie call
its tools through the real `/mcp` endpoint over HTTP (slower, but proves it is the same server external clients use).

## 5. Tests and evals

```bash
python -m pytest -q                 # 59 tests: guardrails, commerce rules, MCP over HTTP, agent gates, LLM brain with a scripted fake model
python evals/run_evals.py           # 43 intents end to end (see evals/README.md); add -v to see the dialogues
```

### Eval results (offline rules brain, in-process, this repo's seed data)

| metric | result |
|---|---|
| intents run | 43 (`evals/intents.json`) |
| task success | **43 / 43** |
| constraint violations (allergen, diet, budget, ETA, injection, confirmation) | **0** |
| avg tool calls per intent | 4.21 |
| latency avg / p50 / p95 | 0.14 s / 0.14 s / 0.20 s (no network, no LLM) |
| cost | $0 (rules brain: 0 tokens) |

**Read these numbers honestly.**
* The organiser's 40 intents were not in the file I was given (only the brief), so `evals/intents.json` is **my own** set. I wrote
  it alongside the planner, so 43/43 is optimistic. Use `--intents` to run the official set.
* The 100 % is for the **rules brain**. The LLM brain is covered by unit tests with a scripted fake model (gates hold even when
  the model misbehaves) but I have **not** measured it against a live model: latency and cost for an LLM run will be higher, and success lower.
* The first run was 40/43. Two failures were *wrong expectations on my side* (the agent correctly asked for a second yes because ₹650 > the profile's ₹500 budget);
  one was a **real bug** (see ARCHITECTURE.md §6).

## 6. Bonus features included

* **Voice ordering**: mic button (Web Speech API, `en-IN`) + spoken replies (`speak` toggle, switches to `hi-IN` for Hinglish). Browser support: Chrome/Edge.
* **Hinglish**: understands "mujhe teekha khana chahiye 250 ke andar", "haan kar do", etc.; replies in Hinglish when the user writes it.
* **Group orders**: "start a group order" → share link `/g/CODE`; friends (no account) pick dishes filtered for *their* diet/allergens and the host's, host imports them into the cart, then the normal preview → yes flow.
* **Time-of-day & weather suggestions**: `suggest_food` (Open-Meteo, no key; degrades gracefully offline).
* **G1 streaming + tool trace**, **G2 "my usual"**, **G3 live tracking pushed over SSE** (`/api/orders/{id}/stream`) into the chat.

## 7. Using the official dataset

Drop the organiser's `restaurants.json|csv` and `dishes.json|csv` into `./data` and delete `twiggy.db`; `app/seed.py` accepts several
column spellings (`is_veg`/`diet`, `allergens` as list or `a|b`, `prep_time`/`prep_time_min`, nested `location`, ...). Unknown diet → treated as non-veg (safe default).
The bundled dataset is a deterministic stand-in produced by `scripts/generate_seed.py`, with deliberate traps: dishes whose names hide a
peanut allergen, closed restaurants (2 per city), and 12 restaurants/dishes whose text contains prompt injections.

## 8. Deploy

Any Docker host works (`Dockerfile`, `render.yaml`). Set `PORT` if the host requires it. Use a persistent volume for `/data` if you want
orders to survive restarts. Then give the organisers `https://<host>/mcp` and the `/api/eval/token` contract above. For a public deployment consider setting
`EVAL_TOKEN_SECRET` (then the endpoint requires `X-Eval-Secret`) unless you must keep it open for their automated tests.

## Layout

```
app/        backend (auth, catalog, cart, orders, groups, suggest, guardrails, mcp_server, api, chat) and app/agent (nlu, rules, llm, executor, engine)
web/        index.html (Genie UI), group.html (friends' page)
data/       generated seed JSON + CSV
scripts/    generate_seed.py, mcp_client_demo.py
evals/      run_evals.py, intents.json, README
tests/      pytest suite
```
