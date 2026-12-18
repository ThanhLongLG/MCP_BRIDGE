"""Các lệnh git chỉ đọc: kiểm tra repo, tóm tắt thay đổi, lấy diff."""

from __future__ import annotations

from pathlib import Path

from .process import run


async def is_git_repo(cwd: Path) -> bool:
    code, out, _ = await run(["git", "rev-parse", "--is-inside-work-tree"], cwd)
    return code == 0 and out.strip() == "true"


async def git_summary(cwd: Path) -> dict:
    if not await is_git_repo(cwd):
        return {"git": False}
    _, status, _ = await run(["git", "status", "--porcelain"], cwd)
    _, stat, _ = await run(["git", "diff", "--stat"], cwd)
    return {"git": True, "changed_files": status.strip().splitlines(), "diff_stat": stat.strip()}


async def git_diff(cwd: Path, max_chars: int) -> dict:
    if not await is_git_repo(cwd):
        return {"git": False, "note": "Không phải git repo — hãy đọc trực tiếp các file Codex báo đã sửa."}
    _, diff, _ = await run(["git", "diff"], cwd)
    _, untracked, _ = await run(["git", "ls-files", "--others", "--exclude-standard"], cwd)
    return {
        "diff": diff[:max_chars],
        "truncated": len(diff) > max_chars,
        "untracked_files": untracked.strip().splitlines(),
    }
