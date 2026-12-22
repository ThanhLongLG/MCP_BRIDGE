"""Các lệnh git chỉ đọc: kiểm tra repo, tóm tắt thay đổi, lấy diff."""

from __future__ import annotations

import hashlib
import json
import re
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


def _relative_status(line: str, prefix: str) -> str:
    """Dòng `git status --porcelain` (đường dẫn theo gốc repo) -> đường dẫn theo thư mục làm việc."""
    def rel(p: str) -> str:
        quote = '"' if p.startswith('"') else ""
        return quote + (p[len(quote):].removeprefix(prefix) or "./")

    return line[:3] + " -> ".join(rel(p) for p in line[3:].split(" -> "))


async def git_summary(cwd: Path) -> dict:
    if not await is_git_repo(cwd):
        return {"git": False}
    _, prefix, _ = await run(["git", "-c", "core.quotepath=off", "rev-parse", "--show-prefix"], cwd)
    _, status, _ = await run(["git", "-c", "core.quotepath=off", "status", "--porcelain", "--", "."], cwd)
    _, stat, _ = await run(["git", "diff", "--relative", *await _diff_base(cwd), "--stat"], cwd)
    # Không strip() cả khối: dòng đầu " M a.py" sẽ mất dấu cách và lệch cột.
    lines = [_relative_status(ln, prefix.strip()) for ln in status.splitlines() if ln.strip()]
    changed = [ln for ln in lines if not _is_junk(ln[3:])]
    result = {"git": True, "changed_files": changed, "diff_stat": stat.strip()}
    if len(changed) != len(lines):
        result["ignored_junk_files"] = len(lines) - len(changed)
    return result


def _fit_diff(diff: str, stat: str, max_chars: int, overflow: str) -> dict:
    """Diff vừa giới hạn thì trả nguyên. Dài quá: overflow="truncate" cắt bớt (cho prompt của Codex);
    overflow="stat" chỉ trả thống kê để Claude xem tiếp từng phần bằng `paths` (đỡ tốn token
    hơn một diff bị cắt dở)."""
    if len(diff) <= max_chars:
        return {"diff": diff, "truncated": False}
    if overflow == "truncate":
        return {"diff": diff[:max_chars], "truncated": True}
    return {
        "diff": None,
        "truncated": True,
        "diff_chars": len(diff),
        "diff_stat": stat.strip(),
        "hint": f"Diff dài {len(diff)} ký tự, vượt max_chars={max_chars}: chỉ trả diff_stat. "
        "Gọi lại với paths=[...] (vài file mỗi lần) để xem từng phần.",
    }


async def git_diff(cwd: Path, max_chars: int, paths: list[str] | None = None, overflow: str = "truncate") -> dict:
    if not await is_git_repo(cwd):
        return {"git": False, "note": "Không phải git repo — hãy đọc trực tiếp các file Codex báo đã sửa."}
    base = await _diff_base(cwd)
    only = ["--", *paths] if paths else []
    _, diff, _ = await run(["git", "diff", "--relative", *base, *only], cwd)
    stat = ""
    if overflow == "stat" and len(diff) > max_chars:
        _, stat, _ = await run(["git", "-c", "core.quotepath=off", "diff", "--relative", *base, "--stat", *only], cwd)
    _, untracked, _ = await run(["git", "-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard", *only], cwd)
    files = untracked.strip().splitlines()
    kept = [f for f in files if not _is_junk(f)]
    result = {**_fit_diff(diff, stat, max_chars, overflow), "untracked_files": kept}
    if len(kept) != len(files):
        result["ignored_junk_files"] = len(files) - len(kept)
    return result


async def changed_paths(cwd: Path) -> list[str]:
    """File đã đổi so với HEAD + file mới chưa track, bỏ file rác. Đường dẫn tính theo `cwd`.

    `--relative`: `git diff` mặc định trả đường dẫn theo gốc repo (khác `ls-files`), nên khi `cwd` là
    thư mục con thì `cwd / đường_dẫn` trỏ tới file không tồn tại. Chỉ tính thay đổi trong `cwd`.
    """
    if not await is_git_repo(cwd):
        return []
    q = ["git", "-c", "core.quotepath=off"]  # giữ nguyên tên file có dấu tiếng Việt
    _, names, _ = await run([*q, "diff", "--relative", *await _diff_base(cwd), "--name-only"], cwd)
    _, untracked, _ = await run([*q, "ls-files", "--others", "--exclude-standard"], cwd)
    paths = dict.fromkeys(names.strip().splitlines() + untracked.strip().splitlines())
    return [p for p in paths if p and not _is_junk(p)]


async def tracked_files(cwd: Path) -> list[str] | None:
    """Mọi file git đang theo dõi (đường dẫn tương đối); None nếu không phải repo."""
    code, out, _ = await run(["git", "-c", "core.quotepath=off", "ls-files"], cwd)
    return [p for p in out.splitlines() if p and not _is_junk(p)] if code == 0 else None


async def head_time(cwd: Path) -> float | None:
    """Thời điểm (epoch giây) của commit HEAD; None nếu chưa có commit hoặc không phải repo."""
    code, out, _ = await run(["git", "log", "-1", "--format=%ct"], cwd)
    return float(out.strip()) if code == 0 and out.strip().isdigit() else None


async def path_diff(cwd: Path, path: str) -> tuple[str, bool]:
    """Diff của một file so với HEAD; file chưa track thì cả nội dung thành dòng `+`.

    Trả (diff, is_new). Không đọc symlink: Codex có thể tạo symlink trỏ tới file bí mật ngoài dự án.
    """
    if path.startswith("-"):  # tên file từ git; vẫn chặn để git không hiểu thành cờ
        return "", False
    _, diff, _ = await run(
        ["git", "diff", "--relative", "--no-color", "--no-ext-diff", *await _diff_base(cwd), "--", path], cwd
    )
    if diff:
        return diff, False
    _, tracked, _ = await run(["git", "ls-files", "--", path], cwd)
    f = cwd / path
    if tracked.strip() or f.is_symlink() or not f.is_file():
        return "", False
    return _new_file_diff(f, path), True


def _new_file_diff(f: Path, path: str) -> str:
    """Diff của file chưa track: cả nội dung là dòng mới (file nhị phân chỉ ghi tên, như git)."""
    data = f.read_bytes()
    if b"\0" in data[:8000]:
        return f"Binary files /dev/null and b/{path} differ\n"
    lines = data.decode("utf-8", errors="replace").splitlines()
    return f"--- /dev/null\n+++ b/{path}\n" + "".join(f"+{ln}\n" for ln in lines)


async def review_diff(cwd: Path, max_chars: int) -> dict:
    """Diff cho reviewer, gồm cả nội dung file mới: {"diff", "omitted"}.

    Vượt `max_chars` thì bỏ nguyên file (một file quá lớn không chiếm chỗ của các file khác), chỗ còn
    dư dành cho phần đầu của file bị bỏ đầu tiên. `omitted` = mọi file không hiện đủ, để báo reviewer.
    """
    q = ["git", "-c", "core.quotepath=off"]
    fmt = ["--relative", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
    _, tracked, _ = await run([*q, "diff", *fmt, *await _diff_base(cwd)], cwd)
    # Dòng nội dung trong diff luôn bắt đầu bằng ' ', '+', '-' hoặc '\\' nên chỉ tách đúng ở đầu mỗi file.
    parts = [(p.split("\n", 1)[0].rsplit(" b/", 1)[-1].strip('"'), p)
             for p in re.split(r"(?m)^(?=diff --git )", tracked) if p.strip()]
    _, untracked, _ = await run([*q, "ls-files", "--others", "--exclude-standard"], cwd)
    for path in untracked.splitlines():
        f = cwd / path
        if f.is_symlink() or not f.is_file():  # symlink có thể trỏ tới file bí mật ngoài dự án
            parts.append((path, f"{path}: new symlink or special file, content not shown\n"))
        elif f.stat().st_size > 4 * max_chars:  # chắc chắn không vừa (tối đa 4 byte/ký tự): khỏi đọc
            parts.append((path, ""))
        else:
            parts.append((path, _new_file_diff(f, path)))

    shown, omitted, room = [], [], max_chars
    for path, text in parts:
        if _is_junk(path):
            continue
        if text and len(text) <= room:
            shown.append(text)
            room -= len(text)
        else:
            omitted.append((path, text))
    partial = next((text for _, text in omitted if text), "")
    if partial and room >= 1000:
        shown.append(partial[:room] + "\n[... rest of this file is not shown ...]\n")
    return {"diff": "".join(shown), "omitted": [p for p, _ in omitted]}


def file_hashes(cwd: Path, paths: list[str]) -> dict[str, str]:
    """Hash nội dung từng file (file đã bị xoá có hash rỗng) để biết ai sửa file nào."""
    out = {}
    for p in paths:
        f = cwd / p
        out[p] = hashlib.sha1(f.read_bytes()).hexdigest() if f.is_file() else ""
    return out


async def fingerprint(cwd: Path) -> str:
    """Dấu vân tay của toàn bộ thay đổi hiện tại: giống nhau nghĩa là không có gì mới."""
    paths = await changed_paths(cwd)
    return hashlib.sha1(json.dumps(file_hashes(cwd, sorted(paths))).encode()).hexdigest()


async def branch_files(repo: Path, base: str, branch: str) -> list[str]:
    """File khác nhau giữa commit `base` và nhánh `branch`."""
    _, out, _ = await run(["git", "-c", "core.quotepath=off", "diff", "--name-only", f"{base}..{branch}"], repo)
    return [p for p in out.strip().splitlines() if p and not _is_junk(p)]


async def branch_diff(
    repo: Path, branch: str, max_chars: int, paths: list[str] | None = None, overflow: str = "truncate"
) -> dict:
    """Diff của nhánh so với điểm nó tách ra từ HEAD hiện tại (như một PR)."""
    if not branch or branch.startswith("-"):  # tránh git hiểu tên nhánh thành một cờ
        raise ValueError(f"Tên nhánh không hợp lệ: {branch!r}")
    code, base, err = await run(["git", "merge-base", "HEAD", branch], repo)
    if code != 0:
        raise ValueError(f"Không tìm thấy nhánh {branch} hoặc điểm chung với HEAD: {err.strip()}")
    base = base.strip()
    only = ["--", *paths] if paths else []
    _, diff, _ = await run(["git", "diff", f"{base}..{branch}", *only], repo)
    stat = ""
    if overflow == "stat" and len(diff) > max_chars:
        _, stat, _ = await run(["git", "-c", "core.quotepath=off", "diff", "--stat", f"{base}..{branch}", *only], repo)
    _, log, _ = await run(["git", "log", "--oneline", f"{base}..{branch}"], repo)
    return {
        "branch": branch,
        "base": base,
        "commits": log.strip().splitlines(),
        "files": await branch_files(repo, base, branch),
        **_fit_diff(diff, stat, max_chars, overflow),
    }
