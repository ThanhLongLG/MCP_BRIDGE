"""Tạo MCP server và đăng ký tool + prompt."""

from __future__ import annotations

import asyncio
import functools
import time

from mcp.server.fastmcp import FastMCP

from .prompts import ALL_PROMPTS
from .tools import ALL_TOOLS

HEARTBEAT_SEC = 60


def _with_heartbeat(mcp: FastMCP, fn):
    """Báo tiến độ định kỳ trong lúc tool chạy.

    Claude Code huỷ lời gọi tool stdio nếu 30 phút không có phản hồi hay tiến độ nào, trong khi
    codex_run_team có thể chạy cả tiếng. Client không xin tiến độ thì `report_progress` không gửi gì.
    `functools.wraps` giữ nguyên tên, chữ ký và docstring: schema mà Claude thấy không đổi.
    """

    async def beat() -> None:
        ctx = mcp.get_context()
        t0 = time.monotonic()
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_SEC)
                sec = time.monotonic() - t0
                await ctx.report_progress(sec, message=f"{fn.__name__}: đang chạy, đã {sec / 60:.0f} phút")
        except Exception:  # noqa: BLE001 - báo tiến độ không bao giờ được làm hỏng tool
            pass

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        task = asyncio.ensure_future(beat())
        try:
            return await fn(*args, **kwargs)
        finally:
            task.cancel()

    return wrapper


def create_app() -> FastMCP:
    mcp = FastMCP("codex-bridge")
    for fn in ALL_TOOLS:
        mcp.tool()(_with_heartbeat(mcp, fn))
    for fn in ALL_PROMPTS:
        mcp.prompt()(fn)
    return mcp
