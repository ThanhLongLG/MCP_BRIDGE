"""Giới hạn file/thư mục agent được sửa trong một việc (`allowed_paths`).

Sandbox của Codex chỉ giới hạn được ở mức working_dir, nên ở đây làm hai việc: dặn agent trong prompt, rồi
so nội dung file trước và sau khi agent chạy. Sửa ra ngoài thì báo tên file, không tự hoàn tác: có thể đó là
thay đổi cần thiết, Claude hoặc người dùng quyết định. File bị gitignore thì không phát hiện được.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath

from .git import GitError, cap, change_hashes, is_git_repo, touched
from .roles import is_test_path


def normalize(paths: list[str] | None) -> list[str]:
    """Đường dẫn tương đối dạng a/b (theo working_dir). Rỗng = không giới hạn."""
    out = []
    for raw in paths or []:
        p = raw.strip().replace("\\", "/")
        parts = PurePosixPath(p).parts
        if not p or p.startswith("/") or PureWindowsPath(p).drive or ".." in parts:
            raise ValueError(f"allowed_paths: {raw!r} không hợp lệ, cần đường dẫn tương đối bên trong working_dir.")
        if "*" in p or "?" in p:
            raise ValueError(f"allowed_paths: {raw!r} không hỗ trợ ký tự đại diện, hãy ghi thư mục hoặc file cụ thể.")
        out.append("/".join(parts) or ".")
    return list(dict.fromkeys(out))


async def prepare(cwd: Path, paths: list[str] | None) -> list[str]:
    """Kiểm tra trước khi tốn lượt agent nào."""
    allowed = normalize(paths)
    if allowed and not await is_git_repo(cwd):
        raise ValueError("allowed_paths cần working_dir là git repo (so thay đổi bằng git).")
    return allowed


def _key(path: str) -> str:
    return path.lower() if os.name == "nt" else path  # Windows không phân biệt hoa thường


def _inside(path: str, root: str) -> bool:
    path, root = _key(path), _key(root)
    return root == "." or path == root or path.startswith(root + "/")


def outside(allowed: list[str], files: list[str], tests_ok: bool = False) -> list[str]:
    """File nằm ngoài phạm vi. `tests_ok`: file test luôn được phép (vai tester)."""
    return [f for f in files if not any(_inside(f, a) for a in allowed) and not (tests_ok and is_test_path(f))]


def overlap(a: list[str], b: list[str]) -> bool:
    return any(_inside(x, y) or _inside(y, x) for x in a for y in b)


def rule(allowed: list[str]) -> str:
    """Đoạn dặn agent (tiếng Anh), nối vào cuối plan. Không giới hạn thì rỗng."""
    if not allowed:
        return ""
    return (
        "\n\n## Scope limit\nOnly create, edit or delete files inside these paths:\n- " + "\n- ".join(allowed)
        + "\nEverything else is out of bounds, even if the plan seems to need it: leave it unchanged and list it under "
        '"## Problems / questions for the planner". (The tester may also add test files where this project keeps them.)\n'
    )


async def guard(cwd: Path, allowed: list[str], exec_fn) -> dict:
    """Chạy `exec_fn()` (một lượt agent); thêm `outside_files` vào kết quả nếu agent sửa ra ngoài phạm vi."""
    if not allowed:
        return await exec_fn()
    before = await change_hashes(cwd)
    res = await exec_fn()
    try:
        bad = outside(allowed, touched(before, await change_hashes(cwd)))
    except GitError as e:  # agent đã chạy xong: giữ báo cáo, chỉ nói là chưa kiểm tra được
        return {**res, "scope_error": f"{e}. Chưa kiểm tra được allowed_paths."}
    return {**res, **(cap("outside_files", bad) if bad else {})}
