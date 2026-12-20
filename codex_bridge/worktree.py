"""Git worktree cho chạy song song: mỗi việc một thư mục + một nhánh `codex/<tên>`.

Worktree nằm CẠNH repo (`<repo>.codex-wt/<tên>`), không nằm trong repo, để công cụ test
của dự án (jest, pytest...) không quét nhầm vào bản sao.
"""

from __future__ import annotations

import re
import tempfile
import unicodedata
from pathlib import Path

from .git import changed_paths
from .process import run

WT_SUFFIX = ".codex-wt"
BRANCH_PREFIX = "codex/"


def slug(name: str) -> str:
    """'Xuất báo cáo CSV' -> 'xuat-bao-cao-csv' (dùng làm tên thư mục và tên nhánh)."""
    s = unicodedata.normalize("NFKD", name.replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40].strip("-")
    if not s:
        raise ValueError(f"Tên việc không hợp lệ: {name!r}")
    return s


async def _git(cwd: Path, *args: str) -> tuple[int, str, str]:
    return await run(["git", "-c", "core.quotepath=off", *args], cwd)


async def repo_root(cwd: Path) -> Path:
    code, out, _ = await _git(cwd, "rev-parse", "--show-toplevel")
    if code != 0:
        raise ValueError(f"{cwd} không phải git repo: chạy song song cần git.")
    return Path(out.strip()).resolve()


async def head_commit(repo: Path) -> str:
    code, out, _ = await _git(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    if code != 0:
        raise ValueError("Repo chưa có commit nào: hãy commit một lần trước khi chạy song song.")
    return out.strip()


def wt_path(repo: Path, name: str) -> Path:
    return repo.parent / f"{repo.name}{WT_SUFFIX}" / slug(name)


async def create(repo: Path, name: str, base: str) -> tuple[Path, str]:
    """Tạo worktree mới từ commit `base` trên nhánh mới `codex/<slug>`."""
    path, branch = wt_path(repo, name), BRANCH_PREFIX + slug(name)
    if path.exists():
        raise ValueError(f"Đã có thư mục {path}: dọn bằng codex_worktree_cleanup hoặc đổi tên việc.")
    code, _, _ = await _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    if code == 0:
        raise ValueError(f"Nhánh {branch} đã tồn tại: merge/xoá nhánh đó hoặc đổi tên việc.")
    code, _, err = await _git(repo, "worktree", "add", "-b", branch, str(path), base)
    if code != 0:
        raise RuntimeError(f"git worktree add thất bại: {err.strip()}")
    return path, branch


async def commit_all(wt: Path, message: str) -> str | None:
    """Commit mọi thay đổi thật (bỏ file rác) trong worktree. Trả về hash, hoặc None nếu không có gì."""
    paths = await changed_paths(wt)
    if not paths:
        return None
    await _git(wt, "add", "-A", "--", *paths)
    # KHÔNG chạy hook: với husky/pre-commit (core.hooksPath trỏ vào thư mục trong repo) Codex sửa được
    # hook, và server chạy hook ngoài sandbox. --no-verify chưa đủ (post-commit, prepare-commit-msg
    # vẫn chạy), nên trỏ hooksPath vào một thư mục rỗng.
    with tempfile.TemporaryDirectory() as no_hooks:
        commit = ["-c", f"core.hooksPath={no_hooks}", "commit", "--no-verify", "-q", "-m", message]
        code, _, err = await _git(wt, *commit)
        if code != 0 and any(s in err for s in ("user.email", "identity", "who you are")):
            # Máy chưa cấu hình tên/email git: ký tên codex-bridge cho nhánh tạm này.
            code, _, err = await _git(wt, "-c", "user.name=codex-bridge", "-c", "user.email=codex-bridge@localhost", *commit)
    if code != 0:
        raise RuntimeError(f"git commit thất bại: {err.strip()}")
    _, sha, _ = await _git(wt, "rev-parse", "HEAD")
    return sha.strip()


async def list_codex_worktrees(repo: Path) -> list[dict]:
    """Các worktree đang mở trên nhánh codex/* của repo."""
    _, out, _ = await _git(repo, "worktree", "list", "--porcelain")
    items, cur = [], {}
    for line in out.splitlines() + [""]:
        if not line:
            if cur.get("branch", "").startswith("refs/heads/" + BRANCH_PREFIX):
                items.append({"path": cur["worktree"], "branch": cur["branch"].removeprefix("refs/heads/")})
            cur = {}
        elif " " in line:
            k, v = line.split(" ", 1)
            cur[k] = v
    return items


async def remove(repo: Path, path: str, force: bool = False) -> tuple[bool, str]:
    """Gỡ worktree (giữ nhánh). Không force thì git từ chối nếu còn thay đổi chưa commit."""
    args = ["worktree", "remove", *(["--force"] if force else []), path]
    code, _, err = await _git(repo, *args)
    return code == 0, err.strip()
