"""Git worktree cho chạy song song: mỗi việc một thư mục + một nhánh `codex/<tên>`.

Worktree nằm CẠNH repo (`<repo>.codex-wt/<tên>`), không nằm trong repo, để công cụ test
của dự án (jest, pytest...) không quét nhầm vào bản sao.
"""

from __future__ import annotations

import os
import re
import tempfile
import unicodedata
from pathlib import Path

from .git import changed_paths
from .process import run
from .workspace import check_dir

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


BIG_TIMEOUT = 600  # giây cho lệnh phải ghi cả cây file (worktree add, add, commit) trên repo lớn


async def _git(cwd: Path, *args: str, **kw) -> tuple[int, str, str]:
    return await run(["git", "-c", "core.quotepath=off", *args], cwd, **kw)


async def repo_root(cwd: Path) -> Path:
    code, out, _ = await _git(cwd, "rev-parse", "--show-toplevel")
    if code != 0:
        raise ValueError(f"{cwd} không phải git repo: chạy song song cần git.")
    # Worktree, commit và diff nhánh là việc của CẢ repo: working_dir được phép chưa đủ, gốc repo cũng phải được phép.
    return check_dir(out.strip())


async def head_commit(repo: Path) -> str:
    code, out, _ = await _git(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    if code != 0:
        raise ValueError("Repo chưa có commit nào: hãy commit một lần trước khi chạy song song.")
    return out.strip()


async def has_dir(repo: Path, commit: str, path: str) -> bool:
    """Thư mục `path` (theo gốc repo) có trong `commit` không."""
    code, out, _ = await _git(repo, "cat-file", "-t", f"{commit}:{path}")
    return code == 0 and out.strip() == "tree"


def wt_home(repo: Path) -> Path:
    return repo.parent / f"{repo.name}{WT_SUFFIX}"


def wt_path(repo: Path, name: str) -> Path:
    return wt_home(repo) / slug(name)


async def create(repo: Path, name: str, base: str) -> tuple[Path, str]:
    """Tạo worktree mới từ commit `base` trên nhánh mới `codex/<slug>`."""
    path, branch = wt_path(repo, name), BRANCH_PREFIX + slug(name)
    if path.exists():
        raise ValueError(f"Đã có thư mục {path}: dọn bằng codex_worktree_cleanup hoặc đổi tên việc.")
    code, _, _ = await _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    if code == 0:
        raise ValueError(f"Nhánh {branch} đã tồn tại: merge/xoá nhánh đó hoặc đổi tên việc.")
    try:
        code, _, err = await _git(repo, "worktree", "add", "-b", branch, str(path), base, timeout=BIG_TIMEOUT)
        if code != 0:
            raise RuntimeError(f"git worktree add thất bại: {err.strip()}")
    except BaseException:  # kể cả bị huỷ: git có thể đã tạo nhánh trước khi dừng
        await discard(repo, path, branch)
        raise
    return path, branch


async def discard(repo: Path, path: Path, branch: str) -> None:
    """Bỏ worktree VÀ nhánh. Chỉ dùng cho cái vừa được `create` tạo, chưa có việc nào chạy trong đó."""
    await _git(repo, "worktree", "remove", "--force", "--force", str(path))  # hai lần: gỡ cả worktree đang khoá
    await _git(repo, "worktree", "prune")
    await _git(repo, "branch", "-D", branch)


async def commit_all(wt: Path, message: str) -> str | None:
    """Commit mọi thay đổi thật (bỏ file rác) trong worktree. Trả về hash, hoặc None nếu không có gì."""
    paths = await changed_paths(wt)
    if not paths:
        return None
    if any(not os.path.lexists(wt / p) for p in paths):
        # File đã `git rm` không còn trong cả index lẫn đĩa: đã stage sẵn, đưa vào `git add` sẽ báo lỗi.
        _, indexed, _ = await _git(wt, "ls-files", "-z")
        known = set(indexed.split("\0"))
        paths = [p for p in paths if p in known or os.path.lexists(wt / p)]
    if paths:
        # Danh sách file đi qua stdin: hàng nghìn file sẽ vượt giới hạn độ dài dòng lệnh của Windows.
        code, _, err = await _git(wt, "--literal-pathspecs", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
                                  stdin_text="\0".join(paths), timeout=BIG_TIMEOUT)
        if code != 0:
            raise RuntimeError(f"git add thất bại: {err.strip()[-500:]}")
    # KHÔNG chạy hook: với husky/pre-commit (core.hooksPath trỏ vào thư mục trong repo) Codex sửa được
    # hook, và server chạy hook ngoài sandbox. --no-verify chưa đủ (post-commit, prepare-commit-msg
    # vẫn chạy), nên trỏ hooksPath vào một thư mục rỗng.
    with tempfile.TemporaryDirectory() as no_hooks:
        commit = ["-c", f"core.hooksPath={no_hooks}", "commit", "--no-verify", "-q", "-m", message]
        code, _, err = await _git(wt, *commit, timeout=BIG_TIMEOUT)
        if code != 0 and any(s in err for s in ("user.email", "identity", "who you are")):
            # Máy chưa cấu hình tên/email git: ký tên codex-bridge cho nhánh tạm này.
            code, _, err = await _git(wt, "-c", "user.name=codex-bridge", "-c", "user.email=codex-bridge@localhost", *commit,
                                      timeout=BIG_TIMEOUT)
    if code != 0:
        raise RuntimeError(f"git commit thất bại: {err.strip()}")
    _, sha, _ = await _git(wt, "rev-parse", "HEAD")
    return sha.strip()


async def list_codex_worktrees(repo: Path) -> list[dict]:
    """Các worktree đang mở trên nhánh codex/* của repo.

    `ours`: nằm trong `<repo>.codex-wt/`, tức do bridge tạo. Nhánh codex/* ở chỗ khác là của người dùng
    hoặc công cụ khác (chính app Codex cũng đặt tên nhánh codex/...).
    """
    _, out, _ = await _git(repo, "worktree", "list", "--porcelain")
    items, cur = [], {}
    home = wt_home(repo).resolve()
    for line in out.splitlines() + [""]:
        if not line:
            if cur.get("branch", "").startswith("refs/heads/" + BRANCH_PREFIX):
                items.append({"path": cur["worktree"], "branch": cur["branch"].removeprefix("refs/heads/"),
                              "ours": Path(cur["worktree"]).resolve().parent == home})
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
