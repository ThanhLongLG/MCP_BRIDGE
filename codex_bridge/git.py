"""Các lệnh git chỉ đọc: kiểm tra repo, tóm tắt thay đổi, lấy diff."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from .config import FILES_MAX
from .process import run, timed_out

# Phần đầu của MỌI lệnh git mà server chạy.
# - quotepath=off: giữ nguyên tên file có dấu tiếng Việt.
# - hooksPath trỏ vào chỗ không tồn tại = không hook nào chạy. Dự án dùng husky để hook ngay trong repo, tức Codex
#   sửa được, còn server chạy ngoài sandbox. Ngay `git diff` / `git status` cũng chạy hook post-index-change.
GIT = ("git", "-c", "core.quotepath=off", "-c", "core.hooksPath=/dev/null")

# File sinh ra khi chạy code/test, không phải thay đổi thật: lọc khỏi danh sách file mới.
_JUNK_DIRS = {"__pycache__", ".pytest_cache"}
_JUNK_SUFFIXES = {".pyc", ".pyo"}


def _is_junk(path: str) -> bool:
    p = PurePosixPath(path.strip().strip('"').rstrip("/"))
    return bool(_JUNK_DIRS.intersection(p.parts)) or p.suffix in _JUNK_SUFFIXES


class GitError(RuntimeError):
    """Lệnh git hỏng hoặc quá giờ. Phải báo ra: output rỗng của nó trông y hệt "không có thay đổi"."""


async def _run_git(cwd: Path, *args: str) -> tuple[int, str, str]:
    """Chạy git, chỉ ném lỗi khi quá giờ (dùng khi mã thoát khác 0 là câu trả lời hợp lệ)."""
    code, out, err = await run([*GIT, *args], cwd)
    if timed_out(code, err):
        raise GitError(f"git {args[0]} quá giờ")
    return code, out, err


async def _git(cwd: Path, *args: str) -> str:
    """Chạy git, trả stdout; mã thoát khác 0 thì ném GitError."""
    code, out, err = await _run_git(cwd, *args)
    if code != 0:
        raise GitError(f"git {args[0]} lỗi (mã {code}): {err.strip()[-300:]}")
    return out


def _names(out: str) -> list[str]:
    """Tên file từ output `-z` (git không bọc nháy tên có ký tự đặc biệt), bỏ file rác."""
    return [p for p in out.split("\0") if p and not _is_junk(p)]


def cap(key: str, items: list) -> dict:
    """{key: tối đa FILES_MAX mục}, thêm `<key>_total` khi bị cắt."""
    return {key: items[:FILES_MAX], **({f"{key}_total": len(items)} if len(items) > FILES_MAX else {})}


_STAT = ("--stat", f"--stat-count={FILES_MAX}")  # dòng tổng ở cuối vẫn tính đủ mọi file


async def is_git_repo(cwd: Path) -> bool:
    code, out, _ = await _run_git(cwd, "rev-parse", "--is-inside-work-tree")
    return code == 0 and out.strip() == "true"


async def _diff_base(cwd: Path) -> list[str]:
    """So với HEAD để thấy cả thay đổi đã stage; repo chưa có commit thì so với index rỗng."""
    code, _, _ = await _run_git(cwd, "rev-parse", "--verify", "--quiet", "HEAD")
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
    """Không ném lỗi git: hàm này chạy SAU khi Codex xong, lỗi ở đây không được làm mất báo cáo."""
    try:
        return await _summary(cwd)
    except GitError as e:
        return {"git": True, "git_error": f"{e}. Không biết file nào đã đổi: hãy tự kiểm tra bằng git status."}


async def _summary(cwd: Path) -> dict:
    if not await is_git_repo(cwd):
        return {"git": False}
    prefix = await _git(cwd, "rev-parse", "--show-prefix")
    status = await _git(cwd, "status", "--porcelain", "--", ".")
    stat = await _git(cwd, "diff", "--relative", *await _diff_base(cwd), *_STAT)
    # Không strip() cả khối: dòng đầu " M a.py" sẽ mất dấu cách và lệch cột.
    lines = [_relative_status(ln, prefix.strip()) for ln in status.splitlines() if ln.strip()]
    changed = [ln for ln in lines if not _is_junk(ln[3:])]
    result = {"git": True, **cap("changed_files", changed), "diff_stat": stat.strip()}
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
    diff = await _git(cwd, "diff", "--relative", *base, *only)
    stat = ""
    if overflow == "stat" and len(diff) > max_chars:
        stat = await _git(cwd, "diff", "--relative", *base, *_STAT, *only)
    untracked = await _git(cwd, "ls-files", "-z", "--others", "--exclude-standard", *only)
    kept = _names(untracked)
    result = {**_fit_diff(diff, stat, max_chars, overflow), **cap("untracked_files", kept)}
    if junk := untracked.count("\0") - len(kept):
        result["ignored_junk_files"] = junk
    return result


async def changed_paths(cwd: Path) -> list[str]:
    """File đã đổi so với HEAD + file mới chưa track, bỏ file rác. Đường dẫn tính theo `cwd`.

    `--relative`: `git diff` mặc định trả đường dẫn theo gốc repo (khác `ls-files`), nên khi `cwd` là
    thư mục con thì `cwd / đường_dẫn` trỏ tới file không tồn tại. Chỉ tính thay đổi trong `cwd`.
    """
    if not await is_git_repo(cwd):
        return []
    names = await _git(cwd, "diff", "--relative", *await _diff_base(cwd), "--name-only", "-z")
    untracked = await _git(cwd, "ls-files", "-z", "--others", "--exclude-standard")
    return list(dict.fromkeys(_names(names) + _names(untracked)))


async def tracked_files(cwd: Path) -> list[str] | None:
    """Mọi file git đang theo dõi (đường dẫn tương đối); None nếu không phải repo."""
    code, out, _ = await run([*GIT, "ls-files"], cwd)
    return [p for p in out.splitlines() if p and not _is_junk(p)] if code == 0 else None


async def head_time(cwd: Path) -> float | None:
    """Thời điểm (epoch giây) của commit HEAD; None nếu chưa có commit hoặc không phải repo."""
    code, out, _ = await run([*GIT, "log", "-1", "--format=%ct"], cwd)
    return float(out.strip()) if code == 0 and out.strip().isdigit() else None


def _new_file_diff(f: Path, path: str) -> str:
    """Diff của file chưa track: cả nội dung là dòng mới (file nhị phân chỉ ghi tên, như git)."""
    try:
        data = f.read_bytes()
    except OSError as e:  # đang bị tiến trình khác khoá, không có quyền đọc...
        return f"{path}: new file, could not be read ({type(e).__name__})\n"
    if b"\0" in data[:8000]:
        return f"Binary files /dev/null and b/{path} differ\n"
    lines = data.decode("utf-8", errors="replace").splitlines()
    return f"--- /dev/null\n+++ b/{path}\n" + "".join(f"+{ln}\n" for ln in lines)


async def file_diffs(cwd: Path, max_new_bytes: int | None = None) -> list[tuple[str, str, bool]]:
    """Diff từng file so với HEAD: [(đường dẫn, diff, là file mới)]. File chưa track: cả nội dung là dòng `+`.

    Chỉ gọi git vài lần cho cả dự án, không phải cho từng file (Codex có thể tạo hàng nghìn file).
    File mới lớn hơn `max_new_bytes` thì không đọc, diff rỗng.
    """
    fmt = ["--relative", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
    tracked = await _git(cwd, "diff", *fmt, *await _diff_base(cwd))
    # Dòng nội dung trong diff luôn bắt đầu bằng ' ', '+', '-' hoặc '\\' nên chỉ tách đúng ở đầu mỗi file.
    out = [(p.split("\n", 1)[0].rsplit(" b/", 1)[-1].strip('"'), p, False)
           for p in re.split(r"(?m)^(?=diff --git )", tracked) if p.strip()]
    for path in _names(await _git(cwd, "ls-files", "-z", "--others", "--exclude-standard")):
        f = cwd / path
        if f.is_symlink() or not f.is_file():  # Codex có thể tạo symlink trỏ tới file bí mật ngoài dự án
            text = f"{path}: new symlink or special file, content not shown\n"
        elif max_new_bytes is not None and f.stat().st_size > max_new_bytes:
            text = ""
        else:
            text = _new_file_diff(f, path)
        out.append((path, text, True))
    return [d for d in out if not _is_junk(d[0])]


async def review_diff(cwd: Path, max_chars: int) -> dict:
    """Diff cho reviewer, gồm cả nội dung file mới: {"diff", "omitted"}.

    Vượt `max_chars` thì bỏ nguyên file (một file quá lớn không chiếm chỗ của các file khác), chỗ còn
    dư dành cho phần đầu của file bị bỏ đầu tiên. `omitted` = mọi file không hiện đủ, để báo reviewer.
    """
    shown, omitted, room = [], [], max_chars
    # UTF-8 tối đa 4 byte/ký tự: file mới lớn hơn mức này chắc chắn không vừa, khỏi đọc.
    for path, text, _ in await file_diffs(cwd, max_new_bytes=4 * max_chars):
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
    """Hash nội dung từng file (file đã bị xoá có hash rỗng) để biết ai sửa file nào.

    File không đọc được (đang bị khoá, không có quyền) thì dùng kích thước + giờ sửa thay cho nội dung.
    """
    out = {}
    for p in paths:
        f = cwd / p
        try:
            out[p] = hashlib.sha1(f.read_bytes()).hexdigest() if f.is_file() else ""
        except OSError:
            try:
                st = f.stat()
                out[p] = f"unreadable:{st.st_size}:{st.st_mtime_ns}"
            except OSError:
                out[p] = "unreadable"
    return out


async def change_hashes(cwd: Path) -> dict[str, str]:
    """Hash của mọi file đang khác HEAD: chụp trước và sau một lượt agent rồi so bằng `touched`."""
    return file_hashes(cwd, await changed_paths(cwd))


def touched(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """File có nội dung đổi giữa hai lần chụp (gồm cả file bị xoá hoặc trở lại giống HEAD)."""
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


async def fingerprint(cwd: Path) -> str:
    """Dấu vân tay của toàn bộ thay đổi hiện tại: giống nhau nghĩa là không có gì mới."""
    paths = await changed_paths(cwd)
    return hashlib.sha1(json.dumps(file_hashes(cwd, sorted(paths))).encode()).hexdigest()


async def branch_files(repo: Path, base: str, branch: str) -> list[str]:
    """File khác nhau giữa commit `base` và nhánh `branch`."""
    return _names(await _git(repo, "diff", "--name-only", "-z", f"{base}..{branch}"))


async def branch_diff(
    repo: Path, branch: str, max_chars: int, paths: list[str] | None = None, overflow: str = "truncate"
) -> dict:
    """Diff của nhánh so với điểm nó tách ra từ HEAD hiện tại (như một PR)."""
    if not branch or branch.startswith("-"):  # tránh git hiểu tên nhánh thành một cờ
        raise ValueError(f"Tên nhánh không hợp lệ: {branch!r}")
    code, base, err = await run([*GIT, "merge-base", "HEAD", branch], repo)
    if code != 0:
        raise ValueError(f"Không tìm thấy nhánh {branch} hoặc điểm chung với HEAD: {err.strip()}")
    base = base.strip()
    only = ["--", *paths] if paths else []
    diff = await _git(repo, "diff", f"{base}..{branch}", *only)
    stat = ""
    if overflow == "stat" and len(diff) > max_chars:
        stat = await _git(repo, "diff", *_STAT, f"{base}..{branch}", *only)
    log = await _git(repo, "log", "--oneline", f"{base}..{branch}")
    return {
        "branch": branch,
        "base": base,
        **cap("commits", log.strip().splitlines()),
        **cap("files", await branch_files(repo, base, branch)),
        **_fit_diff(diff, stat, max_chars, overflow),
    }
