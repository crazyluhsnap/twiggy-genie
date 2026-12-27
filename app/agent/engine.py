"""Runs one Genie turn and streams events. Used by the web chat (SSE) and by the eval script."""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from .. import auth, config
from . import nlu
from .executor import Executor
from .llm import LLMBrain, llm_available
from .rules import RulesBrain
from .session import Session

Emit = Callable[[dict], Awaitable[None]]


def pick_brain_name() -> str:
    mode = config.GENIE_BRAIN
    if mode == "llm" or (mode == "auto" and llm_available()):
        return "llm" if llm_available() else "rules"
    return "rules"


async def run_turn(session: Session, user_id: str, message: str, emit: Emit, brain: str | None = None, backend=None) -> dict:
    user = auth.get_user(user_id)
    session.turn += 1
    session.affirmed_this_turn = bool(session.pending) and nlu.is_affirmative(message)
    ex = Executor(session, user_id, emit, backend=backend)
    name = brain or pick_brain_name()
    await emit({"type": "start", "session_id": session.id, "brain": name})
    try:
        b = LLMBrain(session, user, ex) if name == "llm" else RulesBrain(session, user, ex)
        reply = await b.turn(message)
    except Exception as e:
        if name == "llm":      # degrade gracefully to the deterministic brain
            await emit({"type": "notice", "text": f"LLM unavailable ({type(e).__name__}); using the built-in planner."})
            ex = Executor(session, user_id, emit, backend=backend)
            reply = await RulesBrain(session, user, ex).turn(message)
            name = "rules"
        else:
            raise
    if name == "rules":
        for i in range(0, len(reply), 14):          # stream the text so the UI behaves the same for both brains
            await emit({"type": "token", "text": reply[i:i + 14]})
            await asyncio.sleep(0.004)
    await emit({"type": "done", "reply": reply, "brain": name, "metrics": session.metrics})
    return {"reply": reply, "trace": ex.trace, "brain": name}
