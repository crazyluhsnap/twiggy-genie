"""Genie chat endpoint (SSE streaming) and live order tracking (SSE push)."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import auth, config, orders
from .agent import engine
from .agent.session import drop_session, get_session
from .api import current_user
from .db import db

router = APIRouter()


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


def sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@router.post("/api/chat", tags=["genie"], summary="Chat with Genie (Server-Sent Events stream)")
async def chat(body: ChatIn, user: dict = Depends(current_user)):
    session = get_session(body.session_id, user["id"])
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(ev: dict):
        await queue.put(ev)

    async def worker():
        try:
            await engine.run_turn(session, user["id"], body.message, emit)
        except Exception as e:
            await queue.put({"type": "error", "message": f"{type(e).__name__}: {e}"})
        finally:
            await queue.put(None)

    task = asyncio.create_task(worker())

    async def gen():
        try:
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                yield sse(ev)
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/api/chat/reset", tags=["genie"])
def reset(session_id: str, user: dict = Depends(current_user)):
    drop_session(session_id)
    return {"ok": True}


@router.get("/api/orders/{oid}/stream", tags=["orders"], summary="Live order status (SSE). Accepts ?token= because EventSource cannot set headers")
async def order_stream(oid: str, token: str = Query(...)):
    user = auth.authenticate(token)
    if not user:
        return StreamingResponse(iter([sse({"type": "error", "message": "unauthorized"})]), media_type="text/event-stream", status_code=401)

    async def gen():
        last = None
        while True:
            res = await asyncio.to_thread(orders.track_order, user, oid)
            if not res.ok:
                yield sse({"type": "error", "message": res.error.message})
                return
            o = res.order
            if o.status != last:
                last = o.status
                yield sse({"type": "order", "order": o.model_dump(mode="json")})
            if o.status in ("DELIVERED", "CANCELLED"):
                return
            yield ": keepalive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
