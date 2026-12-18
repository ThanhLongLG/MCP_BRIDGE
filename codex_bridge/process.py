"""Chạy tiến trình con bất đồng bộ, có stdin và giới hạn thời gian."""

from __future__ import annotations

import asyncio
from pathlib import Path


async def run(cmd: list[str], cwd: Path, stdin_text: str | None = None, timeout: int = 60) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(stdin_text.encode("utf-8") if stdin_text is not None else None), timeout
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", f"Hết thời gian chờ ({timeout}s), đã dừng tiến trình."
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
