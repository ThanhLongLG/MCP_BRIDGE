"""Tool chạy lâu phải báo tiến độ định kỳ, và việc đó không được đổi schema tool."""

from __future__ import annotations

import asyncio

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session as connect

from codex_bridge import app
from codex_bridge.tools import ALL_TOOLS


async def slow_tool(sec: float) -> str:
    """Tool giả chạy lâu."""
    await asyncio.sleep(sec)
    return "xong"


async def broken_tool() -> str:
    raise ValueError("hỏng")


def _call(monkeypatch, fn, args, with_progress=True):
    monkeypatch.setattr(app, "HEARTBEAT_SEC", 0.1)
    mcp = FastMCP("t")
    mcp.tool()(app._with_heartbeat(mcp, fn))
    seen = []

    async def on_progress(progress, total, message):
        seen.append((progress, message))

    async def go():
        async with connect(mcp._mcp_server) as client:
            res = await client.call_tool(fn.__name__, args, progress_callback=on_progress if with_progress else None)
            count = len(seen)
            await asyncio.sleep(0.4)
            assert len(seen) == count, "tool xong rồi thì không được báo tiến độ nữa"
            assert len(asyncio.all_tasks()) < 20
            return res

    return asyncio.run(go()), seen


def test_long_tool_reports_increasing_progress(monkeypatch):
    res, seen = _call(monkeypatch, slow_tool, {"sec": 0.6})
    assert res.content[0].text == "xong"
    values = [p for p, _ in seen]
    assert len(values) >= 2 and values == sorted(set(values)) and "slow_tool" in seen[0][1]


def test_tool_works_when_client_does_not_ask_for_progress(monkeypatch):
    res, seen = _call(monkeypatch, slow_tool, {"sec": 0.3}, with_progress=False)
    assert res.content[0].text == "xong" and seen == []


def test_tool_errors_still_reach_the_client(monkeypatch):
    res, _ = _call(monkeypatch, broken_tool, {})
    assert res.isError and "hỏng" in res.content[0].text


def test_wrapping_does_not_change_tool_schemas():
    plain = FastMCP("plain")
    for fn in ALL_TOOLS:
        plain.tool()(fn)

    def dump(mcp):
        return [t.model_dump() for t in asyncio.run(mcp.list_tools())]

    assert dump(app.create_app()) == dump(plain) and len(dump(plain)) == len(ALL_TOOLS)
