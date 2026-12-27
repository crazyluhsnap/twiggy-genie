"""Per-conversation agent state. Held in memory (see ARCHITECTURE.md for the trade-off)."""
from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Session:
    id: str
    user_id: str
    history: list[dict] = field(default_factory=list)          # LLM message history
    pending: dict | None = None                                # {"confirmation_id","total","flags","ack_asked_turn"}
    awaiting: dict | None = None                               # clarification we asked; holds the partial request
    proposal: dict | None = None                               # something the user can accept with "yes"
    constraints: dict = field(default_factory=dict)            # hard limits stated by the user: max_total, max_eta
    last_cart: dict | None = None                              # last cart payload seen from a tool
    last_touched: str | None = None                            # dish id most recently added/changed
    last_restaurant_id: str | None = None
    last_order_id: str | None = None
    turn: int = 0
    affirmed_this_turn: bool = False
    lang: str = "en"
    created: float = field(default_factory=time.time)
    metrics: dict[str, Any] = field(default_factory=lambda: {"tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0})

    def remember(self, parsed: dict) -> None:
        for k in ("max_total", "max_eta"):
            if k in parsed:
                self.constraints[k] = parsed[k]
        if parsed.get("eta_relaxed"):
            self.constraints["eta_relaxed"] = True

    def reset_order_state(self) -> None:
        self.pending = None
        self.proposal = None
        self.constraints = {}
        self.last_touched = None

    def cart_items(self) -> list[dict]:
        return list((self.last_cart or {}).get("items") or [])


_SESSIONS: "OrderedDict[str, Session]" = OrderedDict()
MAX_SESSIONS = 1000


def get_session(session_id: str | None, user_id: str) -> Session:
    if session_id and session_id in _SESSIONS and _SESSIONS[session_id].user_id == user_id:   # sessions are user-bound
        _SESSIONS.move_to_end(session_id)
        return _SESSIONS[session_id]
    sid = uuid.uuid4().hex[:16]
    s = Session(id=sid, user_id=user_id)
    _SESSIONS[sid] = s
    while len(_SESSIONS) > MAX_SESSIONS:
        _SESSIONS.popitem(last=False)
    return s


def drop_session(session_id: str) -> None:
    _SESSIONS.pop(session_id, None)
