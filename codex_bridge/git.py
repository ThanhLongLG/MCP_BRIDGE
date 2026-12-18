"""Các lệnh git chỉ đọc: kiểm tra repo, tóm tắt thay đổi, lấy diff."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from .process import run

# File sinh ra khi chạy code/test, không phải thay đổi thật: lọc khỏi danh sách file mới.
_JUNK_DIRS = {"__pycache__", ".pytest_cache"}
_JUNK_SUFFIXES = {".pyc", ".pyo"}


def _is_junk(path: str) -> bool:
    p = PurePosixPath(path.strip().strip('"').rstrip("/"))
    return bool(_JUNK_DIRS.intersection(p.parts)) or p.suffix in _JUNK_SUFFIXES


async def is_git_repo(cwd: Path) -> bool:
    code, out, _ = await run(["git", "rev-parse", "--is-inside-work-tree"], cwd)
    return code == 0 and out.strip() == "true"


async def _diff_base(cwd: Path) -> list[str]:
    """So với HEAD để thấy cả thay đổi đã stage; repo chưa có commit thì so với index rỗng."""
    code, _, _ = await run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd)
    if code == 0:
        return ["HEAD"]
    # Hash cố định của cây rỗng trong git: diff thư mục làm việc với nó = mọi file đang track.
    return ["4b825dc642cb6eb9a060e54bf8d69288fbee4904"]


async def git_summary(cwd: Path) -> dict:
    if not await is_git_repo(cwd):
        return {"git": False}
    _, status, _ = await run(["git", "status", "--porcelain"], cwd)
    _, stat, _ = await run(["git", "diff", *await _diff_base(cwd), "--stat"], cwd)
    lines = status.strip().splitlines()
    changed = [ln for ln in lines if not _is_junk(ln[3:])]
    result = {"git": True, "changed_files": changed, "diff_stat": stat.strip()}
    if len(changed) != len(lines):
        result["ignored_junk_files"] = len(lines) - len(changed)
    return result


async def git_diff(cwd: Path, max_chars: int) -> dict:
    if not await is_git_repo(cwd):
        return {"git": False, "note": "Không phải git repo — hãy đọc trực tiếp các file Codex báo đã sửa."}
    _, diff, _ = await run(["git", "diff", *await _diff_base(cwd)], cwd)
    _, untracked, _ = await run(["git", "ls-files", "--others", "--exclude-standard"], cwd)
    files = untracked.strip().splitlines()
    kept = [f for f in files if not _is_junk(f)]
    result = {
        "diff": diff[:max_chars],
        "truncated": len(diff) > max_chars,
        "untracked_files": kept,
    }
    if len(kept) != len(files):
        result["ignored_junk_files"] = len(files) - len(kept)
    return result
