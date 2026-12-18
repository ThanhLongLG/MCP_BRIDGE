"""Tạo MCP server và đăng ký tool + prompt."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from .prompts import ALL_PROMPTS
from .tools import ALL_TOOLS


def create_app() -> FastMCP:
    mcp = FastMCP("codex-bridge")
    for fn in ALL_TOOLS:
        mcp.tool()(fn)
    for fn in ALL_PROMPTS:
        mcp.prompt()(fn)
    return mcp
