"""FastAPI application: REST commerce API + MCP at /mcp + Genie chat + static web UI."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import auth, config, mcp_server, orders, seed

log = logging.getLogger("twiggy")
WEB_DIR = config.BASE_DIR / "web"


class McpAuthMiddleware:
    """Reject /mcp requests without a valid bearer token BEFORE they reach the MCP session layer."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            user = await asyncio.to_thread(auth.authenticate, mcp_server.bearer_from_headers(headers))
            if scope["method"] != "OPTIONS" and not user:
                resp = JSONResponse({"error": "unauthorized", "message": "Send 'Authorization: Bearer <token>'. See README."},
                                    status_code=401, headers={"WWW-Authenticate": 'Bearer realm="twiggy"'})
                return await resp(scope, receive, send)
        await self.app(scope, receive, send)


async def simulator_loop():
    while True:
        try:
            await asyncio.to_thread(orders.advance_active)
        except Exception:  # keep the simulator alive
            log.exception("simulator tick failed")
        await asyncio.sleep(1.0)


def create_app() -> FastAPI:
    from . import api, chat

    mcp = mcp_server.build_mcp()
    mcp_app = mcp.streamable_http_app()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        await asyncio.to_thread(seed.seed_if_empty)
        task = asyncio.create_task(simulator_loop())
        async with mcp.session_manager.run():
            yield
        task.cancel()

    app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan,
                  description="Commerce API, MCP server (/mcp) and Genie agent for Twiggy food delivery.")
    app.include_router(api.router)
    app.include_router(chat.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"ok": True}

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/g/{code}", include_in_schema=False)
    def group_page(code: str):
        return FileResponse(WEB_DIR / "group.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    app.mount("/", mcp_app)        # exposes POST /mcp (last, so it never shadows the routes above)
    return McpAuthMiddleware(app)  # type: ignore[return-value]
