# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""The MCP endpoint (backend/app/api/mcp.py) driven by the official MCP Python SDK, in every way a client may connect:
``auto`` (``server/discover``, falling back to ``initialize``), the modern protocol pinned (2026-07-28) and the legacy
``initialize`` handshake. Each connection lists the tools, searches, opens an item and checks that a wrong id is a
tool error (``isError``), not a protocol error.

The SDK is a development tool only (never in requirements.txt or the image): run with uv, which reads the dependency
above::

    MCP_KEY=rc_mcp_... uv run scripts/mcp_conformance.py http://localhost:8765/mcp

The key comes from Account -> AI clients (MCP) on a test instance (the sample library, or DEV). ``--write`` also marks
the first item found as a favourite and takes the mark off again (a key with "allow changes"); never point that at a
real library you care about. Exit 1 when a check fails.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def check(url: str, key: str, mode: str, write: bool) -> list[str]:
    problems: list[str] = []
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=30)
    async with Client(streamable_http_client(url, http_client=http), mode=mode, raise_exceptions=True) as client:
        session = client.session
        era = "modern" if getattr(session, "discover_result", None) else "legacy"
        names = [t.name for t in (await client.list_tools()).tools]
        for needed in ("search_items", "get_item", "library_overview"):
            if needed not in names:
                problems.append(f"{mode}: tool {needed} missing")
        found = await client.call_tool("search_items", {"limit": 3})
        items = (found.structured_content or {}).get("items") or []
        if found.is_error or not items:
            problems.append(f"{mode}: search_items found nothing ({found.content})")
            return problems
        first = items[0]["id"]
        item = await client.call_tool("get_item", {"item_id": first})
        if item.is_error or (item.structured_content or {}).get("id") != first:
            problems.append(f"{mode}: get_item failed")
        missing = await client.call_tool("get_item", {"item_id": 2**52})
        if not missing.is_error:
            problems.append(f"{mode}: an unknown id is no tool error")
        if write:
            for on in (True, False):
                res = await client.call_tool("set_favorite", {"kind": "comic", "id": first, "favorite": on})
                if res.is_error:
                    problems.append(f"{mode}: set_favorite failed: {res.content}")
        print(json.dumps({"mode": mode, "era": era, "tools": len(names), "item": first}))
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url", help="the endpoint, e.g. http://localhost:8765/mcp")
    parser.add_argument("--write", action="store_true", help="also check a write tool (a test instance only)")
    args = parser.parse_args()
    key = os.environ.get("MCP_KEY", "").strip()
    if not key:
        print("MCP_KEY is not set (a key from Account -> AI clients (MCP))", file=sys.stderr)
        return 2
    problems: list[str] = []
    for mode in ("auto", "2026-07-28", "legacy"):
        problems += asyncio.run(check(args.url, key, mode, args.write))
    for p in problems:
        print("FAIL", p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
