"""Tiny real MCP client: connects over Streamable HTTP, lists tools and runs a search.

    python scripts/mcp_client_demo.py http://localhost:8000 [TOKEN]
If no token is given one is minted via POST /api/eval/token.
"""
import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

base = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
token = sys.argv[2] if len(sys.argv) > 2 else httpx.post(
    f"{base}/api/eval/token", json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}).json()["token"]


async def main():
    async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("tools:", [t.name for t in (await s.list_tools()).tools])
            res = await s.call_tool("search_restaurants", {"min_spice": 3, "max_price": 300, "max_eta_minutes": 30})
            for rest in res.structuredContent["restaurants"][:3]:
                print(rest["name"], f"~{rest['eta_minutes']} min", [(d["name"], d["price"]) for d in rest["matching_dishes"]])

asyncio.run(main())
