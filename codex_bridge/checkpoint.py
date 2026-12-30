"""Mốc của từng vòng trong codex_run_team: chụp thư mục làm việc để quay lại được khi Codex sửa hỏng.

Mỗi mốc là một commit nằm ngoài mọi nhánh, giữ bằng ref `refs/codex-bridge/<lần chạy>/<tên>`: tên là `start`
(trước khi Codex chạy) hoặc `r1`, `r2`... (code được kiểm tra ở vòng đó). Chụp qua index riêng nên không đụng
tới nhánh, HEAD hay phần người dùng đã `git add`. Gồm cả file mới chưa track; không gồm file bị gitignore.

Nội dung được giữ đúng từng byte: tắt autocrlf và mọi .gitattributes, nếu không git sẽ đổi LF/CRLF khi khôi phục.
Vì vậy index riêng này khác index của người dùng; nó được giữ lại trong thư mục git để lần chụp sau chỉ đọc file đã đổi.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from .config import CHECKPOINT_MAX_MB, CHECKPOINT_RUNS, FILES_MAX
from .git import GIT, GitError, cap, is_git_repo
from .process import run

PREFIX = "refs/codex-bridge/"
_REF = re.compile(r"refs/codex-bridge/[0-9]{8}-[0-9]{6}-[0-9a-f]{6}/[a-z0-9-]{1,40}")
_NOT_JUNK = [":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/.pytest_cache/**", ":(exclude,glob)**/*.py[co]"]
_WHO = {f"GIT_{role}_{k}": v for role in ("AUTHOR", "COMMITTER")
        for k, v in (("NAME", "codex-bridge"), ("EMAIL", "codex-bridge@localhost"))}
GIT_TIMEOUT = 300
_IGNORED = "ignored: "
# Cây rỗng làm nguồn attributes = không áp dụng .gitattributes nào (text, eol, filter); git cũ hơn 2.41 bỏ qua biến này.
_RAW = {"GIT_ATTR_SOURCE": "4b825dc642cb6eb9a060e54bf8d69288fbee4904"}


def new_run() -> str:
    """Tiền tố ref cho một lần chạy; tên bắt đầu bằng thời gian nên xếp theo tên là xếp theo tuổi."""
    return f"{PREFIX}{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


async def _git(cwd: Path, *args: str, env: dict[str, str] | None = None, stdin: str | None = None) -> str:
    code, out, err = await run([*GIT, "-c", "core.autocrlf=false", *args], cwd,
                               stdin_text=stdin, timeout=GIT_TIMEOUT, env={**_RAW, **(env or {})})
    if code != 0:
        name = next((a for a in args if not a.startswith("-") and "=" not in a), "")
        raise GitError(f"git {name} lỗi (mã {code}): {err.strip()[-300:]}")
    return out


def _size(f: Path) -> int:
    try:
        return f.lstat().st_size
    except OSError:  # file đã bị xoá
        return 0


async def _write_tree(cwd: Path, tmp: str, cached: Path | None) -> str:
    """Cây git của `cwd` lúc này. `cached`: index của lần chụp trước.

    Chép index phải giữ giờ sửa (copy2): git dựa vào giờ đó để biết file nào có thể đã đổi ngay sau khi chụp mà giờ
    và kích thước vẫn như cũ, cần so nội dung. Giờ mới hơn làm git bỏ sót thay đổi đó.
    """
    index = Path(tmp, "index")
    index.unlink(missing_ok=True)
    if cached:
        shutil.copy2(cached, index)
    env = {"GIT_INDEX_FILE": str(index)}
    await _git(cwd, "add", "-A", "--", ".", *_NOT_JUNK, env=env)
    return (await _git(cwd, "write-tree", env=env)).strip()


async def save(cwd: Path, ref: str | None) -> str:
    """Chụp trạng thái hiện tại của `cwd` vào `ref` (None: không giữ, chỉ để so sánh). Trả về mã commit.

    Ném GitError nếu không chụp được.
    """
    names = (await _git(cwd, "ls-files", "-z", "--cached", "--others", "--exclude-standard")).split("\0")
    size = sum(_size(cwd / p) for p in set(names) if p)
    if size > CHECKPOINT_MAX_MB * 1024 * 1024:
        raise GitError(f"thư mục quá lớn để chụp ({size // 1024 // 1024} MB > {CHECKPOINT_MAX_MB} MB)")
    where = hashlib.sha1(str(cwd.resolve()).encode()).hexdigest()[:12]
    cache = Path(cwd, (await _git(cwd, "rev-parse", "--git-path", f"codex-bridge/index-{where}")).strip())
    with tempfile.TemporaryDirectory() as tmp:
        try:
            tree = await _write_tree(cwd, tmp, cache if cache.is_file() else None)
        except GitError:
            if not cache.is_file():
                raise
            tree = await _write_tree(cwd, tmp, None)  # index cũ hỏng, hoặc git gc đã dọn nội dung của nó
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            part = cache.with_name(f"{cache.name}.{uuid.uuid4().hex[:6]}")
            shutil.copy2(Path(tmp, "index"), part)  # giữ giờ sửa, xem _write_tree
            os.replace(part, cache)
        except OSError:  # chỉ để lần sau nhanh hơn
            pass
        code, head, _ = await run([*GIT, "rev-parse", "--verify", "--quiet", "HEAD"], cwd)
        parent = ["-p", head.strip()] if code == 0 else []  # repo chưa có commit nào
        # Ghi lại file đang bị gitignore: Codex có thể sửa .gitignore khiến chúng trông như file mới tạo sau mốc.
        hidden = await _git(cwd, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        message = f"codex-bridge {(ref or '').removeprefix(PREFIX)}\n\n" + "".join(
            f"{_IGNORED}{p}\n" for p in hidden.split("\0") if p and "\n" not in p)
        sha = (await _git(cwd, "commit-tree", tree, *parent, "-F", "-", env=_WHO, stdin=message)).strip()
        if ref:
            await _git(cwd, "update-ref", ref, sha)
    return sha


async def prune(cwd: Path, keep: int = CHECKPOINT_RUNS) -> None:
    """Chỉ giữ mốc của `keep` lần chạy gần nhất. Chỉ xoá ref dưới refs/codex-bridge/."""
    refs = [r for r in (await _git(cwd, "for-each-ref", "--format=%(refname)", PREFIX)).split() if _REF.fullmatch(r)]
    runs = sorted({r.rsplit("/", 1)[0] for r in refs})
    old = set(runs[:-keep] if keep > 0 else runs)
    drop = [f"delete {r}\n" for r in refs if r.rsplit("/", 1)[0] in old]
    if drop:
        await _git(cwd, "update-ref", "--stdin", stdin="".join(drop))


async def restore(cwd: Path, ref: str, apply: bool = True) -> dict:
    """Đưa các file trong `cwd` về đúng như lúc chụp `ref`. Chụp hiện trạng trước (`undo`) để quay lại được.

    `apply=False`: chỉ cho biết file nào sẽ đổi, không đụng gì.
    """
    if not _REF.fullmatch(ref or ""):
        raise ValueError(f"Mốc không hợp lệ: {ref!r} (lấy đúng `checkpoint` / `checkpoint_start` mà codex_run_team trả về)")
    if not await is_git_repo(cwd):
        raise ValueError("working_dir không phải git repo.")
    code, _, _ = await run([*GIT, "rev-parse", "--verify", "--quiet", ref + "^{commit}"], cwd)
    if code != 0:
        raise ValueError(f"Không có mốc {ref}: chỉ giữ mốc của {CHECKPOINT_RUNS} lần chạy gần nhất.")
    undo = f"{ref.rsplit('/', 1)[0]}/undo-{datetime.now():%H%M%S}-{uuid.uuid4().hex[:6]}" if apply else None
    now = await save(cwd, undo)
    fields = (await _git(cwd, "diff", "--name-status", "-z", "--no-renames", "--relative", ref, now)).split("\0")
    changes = list(zip(fields[1::2], fields[0::2]))
    body = (await _git(cwd, "log", "-1", "--format=%B", "--encoding=UTF-8", ref)).splitlines()
    hidden = [ln.removeprefix(_IGNORED) for ln in body if ln.startswith(_IGNORED)]

    def was_hidden(p: str) -> bool:
        return any(p == h or (h.endswith("/") and p.startswith(h)) for h in hidden)

    added = [p for p, s in changes if s == "A" and not was_hidden(p)]  # có bây giờ, chưa có ở mốc
    back = [p for p, s in changes if s != "A"]
    if not apply:
        stat = await _git(cwd, "diff", "--relative", "--no-renames", "--stat", f"--stat-count={FILES_MAX}", now, ref)
        return {"preview": ref, **cap("would_restore", back), **cap("would_delete", added), "diff_stat": stat.strip()}
    skipped = []
    for p in added:
        try:
            (cwd / p).unlink()
        except OSError as e:  # đang bị khoá, hoặc là một repo git lồng bên trong
            skipped.append(f"{p}: {type(e).__name__}")
            continue
        for parent in Path(p).parents[:-1]:  # bỏ thư mục vừa thành rỗng, không ra khỏi cwd
            try:
                (cwd / parent).rmdir()
            except OSError:  # còn file khác
                break
    if back:
        try:
            await _git(cwd, "--literal-pathspecs", "restore", f"--source={ref}", "--worktree",
                       "--pathspec-from-file=-", "--pathspec-file-nul", stdin="\0".join(back))
        except GitError as e:
            raise GitError(f"{e}. Khôi phục dở dang; hiện trạng trước đó còn ở mốc {undo}.") from e
    return {
        "restored": ref,
        "undo": undo,
        **cap("restored_files", back),
        **cap("deleted_files", [p for p in added if not any(s.startswith(p + ": ") for s in skipped)]),
        **({"skipped": skipped} if skipped else {}),
    }
