"""Central configuration. Everything is read from the environment (see .env.example).

Modules access values as ``config.NAME`` (never ``from config import NAME``) so tests
can monkeypatch them.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _f(name: str, default: str) -> str:
    return os.getenv(name, default)


DB_PATH = _f("TWIGGY_DB", str(BASE_DIR / "twiggy.db"))
DATA_DIR = Path(_f("TWIGGY_DATA_DIR", str(BASE_DIR / "data")))

# --- commerce rules ---------------------------------------------------------
CONFIRMATION_TTL_SECONDS = int(_f("CONFIRMATION_TTL_SECONDS", "300"))   # preview -> place window
HIGH_VALUE_THRESHOLD = int(_f("HIGH_VALUE_THRESHOLD", "2000"))          # INR; above this ask again
MAX_QTY_PER_ITEM = int(_f("MAX_QTY_PER_ITEM", "20"))
DELIVERY_FEE = int(_f("DELIVERY_FEE", "0"))                             # INR flat (0 = free delivery promo)
AVG_SPEED_KMPH = float(_f("AVG_SPEED_KMPH", "25"))
ROAD_FACTOR = float(_f("ROAD_FACTOR", "1.3"))                           # straight-line -> road distance

# --- order simulator --------------------------------------------------------
# One simulated minute lasts this many real seconds. 2 => a 35 min order is delivered in ~70 s
SIM_SECONDS_PER_MINUTE = float(_f("SIM_SECONDS_PER_MINUTE", "2"))

# --- auth -------------------------------------------------------------------
TOKEN_TTL_SECONDS = int(_f("TOKEN_TTL_SECONDS", str(30 * 24 * 3600)))
ENABLE_EVAL_TOKEN = _f("ENABLE_EVAL_TOKEN", "1") == "1"
EVAL_TOKEN_SECRET = _f("EVAL_TOKEN_SECRET", "")   # if set, POST /api/eval/token needs header X-Eval-Secret
LOGIN_MAX_FAILS = int(_f("LOGIN_MAX_FAILS", "5"))
LOGIN_LOCK_SECONDS = int(_f("LOGIN_LOCK_SECONDS", "300"))

# --- Genie / LLM ------------------------------------------------------------
GENIE_BRAIN = _f("GENIE_BRAIN", "auto")           # auto | rules | llm
LLM_BASE_URL = _f("LLM_BASE_URL", "")
LLM_API_KEY = _f("LLM_API_KEY", "")
LLM_MODEL = _f("LLM_MODEL", "")
LLM_PRICE_IN_PER_M = float(_f("LLM_PRICE_IN_PER_M", "0"))    # USD per 1M input tokens (for cost reporting)
LLM_PRICE_OUT_PER_M = float(_f("LLM_PRICE_OUT_PER_M", "0"))  # USD per 1M output tokens
GENIE_USE_MCP_HTTP = _f("GENIE_USE_MCP_HTTP", "0") == "1"      # route Genie tool calls through /mcp over HTTP
MCP_INTERNAL_URL = _f("MCP_INTERNAL_URL", "http://127.0.0.1:8000/mcp")
GENIE_MAX_STEPS = int(_f("GENIE_MAX_STEPS", "10"))

# --- misc -------------------------------------------------------------------
WEATHER_ENABLED = _f("WEATHER_ENABLED", "1") == "1"
PUBLIC_BASE_URL = _f("PUBLIC_BASE_URL", "")
