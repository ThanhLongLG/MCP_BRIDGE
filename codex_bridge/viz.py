"""Ghi file Codex vừa sửa (kèm mục đích và diff) vào <dự án>/.codex-bridge/plan.js cho trang plan-view.

Dùng: `before = await snapshot(cwd)` trước khi Codex chạy, `await record(...)` sau đó.
Chỉ ghi file có nội dung đổi trong lần chạy (so hash), để không nhận nhầm chỗ Claude sửa trước đó.
Mục đích từng file lấy từ mục "## Files changed" của báo cáo (Codex tự khai: trang ghi "Codex ghi:").
Dữ liệu chỉ nằm trong file trên máy, không trả về cho Claude (tool chỉ thêm đường dẫn `plan_view`).
Mọi lỗi đều bị nuốt: hiển thị không bao giờ được làm hỏng tool.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from .git import changed_paths, file_hashes, head_time, is_git_repo, path_diff
from .workspace import _log_dir

PLAN_FILE = "plan.js"
PAGE_FILE = "plan-view.html"
PREFIX = "window.PLAN = "
DIFF_MAX = 8000  # ký tự diff mỗi file, để plan.js không phình to
SIZE_MAX = 1_000_000  # ký tự cả plan.js; quá thì bỏ nội dung diff của lần sửa cũ nhất
WHY_MAX = 300
ACTIVITY_MAX = 30
TEMPLATE = Path(__file__).resolve().parent.parent / "docs" / PAGE_FILE

# Server có thể ghi cùng lúc (codex_run_parallel): khoá để không mất bản ghi.
_lock = asyncio.Lock()

# "- path: tóm tắt". Dấu ":" phải có khoảng trắng theo sau, để "D:/x.py" không bị cắt ở ổ đĩa.
_ITEM = re.compile(r"^\s*[-*]\s*`?([^`]+?)`?\s*(?::\s|—|–| - )\s*(.+)$")


async def snapshot(cwd: Path) -> dict[str, str] | None:
    """Hash các file đang khác HEAD trước khi Codex chạy; None nếu không phải git repo hoặc lỗi."""
    try:
        if not await is_git_repo(cwd):
            return None
        return file_hashes(cwd, await changed_paths(cwd))
    except Exception:  # noqa: BLE001 - hiển thị không được làm hỏng tool
        return None


def files_changed(report: str) -> dict[str, str]:
    """Mục "## Files changed" của báo cáo: {đường dẫn: tóm tắt một dòng}."""
    out: dict[str, str] = {}
    inside = False
    for line in report.splitlines():
        if line.startswith("## "):
            inside = line.strip().lower().startswith("## files changed")
            continue
        m = _ITEM.match(line) if inside else None
        if m:
            path = m.group(1).strip().replace("\\", "/").removeprefix("./")
            out[path] = m.group(2).strip()[:WHY_MAX]
    return out


def _why(path: str, purposes: dict[str, str]) -> str:
    if path in purposes:
        return purposes[path]
    # Codex có thể ghi đường dẫn tuyệt đối hoặc chỉ tên file.
    for reported, why in purposes.items():
        if reported.endswith("/" + path) or path.endswith("/" + reported):
            return why
    return ""


def _load(path: Path) -> dict:
    if not path.is_file():
        return {"title": "Việc giao cho Codex", "steps": []}
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("window.PLAN"):
        text = text.split("=", 1)[1].strip()
    data = json.loads(text.rstrip(";").strip())
    return data if isinstance(data, dict) else {"steps": []}


def _edits(plan: dict) -> list[dict]:
    found = list(plan.get("edits", []))
    for s in plan.get("steps", []) if isinstance(plan.get("steps"), list) else []:
        if isinstance(s, dict):
            found += s.get("edits", [])
    return [e for e in found if isinstance(e, dict)]


def _dump(plan: dict) -> str:
    text = PREFIX + json.dumps(plan, ensure_ascii=False, indent=2) + ";\n"
    if len(text) <= SIZE_MAX:
        return text
    # Quá lớn: bỏ nội dung diff từ lần sửa cũ nhất, giữ tên file và số dòng.
    extra = len(text) - SIZE_MAX
    for e in sorted(_edits(plan), key=lambda e: str(e.get("at", ""))):
        if extra <= 0:
            break
        if e.get("diff"):
            extra -= len(json.dumps(e["diff"], ensure_ascii=False))
            e.update(diff="", dropped=True, truncated=False)
    return PREFIX + json.dumps(plan, ensure_ascii=False, indent=2) + ";\n"


def _save(path: Path, plan: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(_dump(plan), encoding="utf-8")
    os.replace(tmp, path)


def _archive_if_stale(log_dir: Path, plan_path: Path, head_ts: float | None) -> None:
    """Kế hoạch không còn bước "doing" và cũ hơn commit mới nhất = việc trước đã xong:
    chuyển sang `<ngày giờ>-plan.js` (rotate_logs nén cùng log) để trang chỉ hiện việc hiện tại."""
    if head_ts is None or not plan_path.is_file():
        return
    mtime = plan_path.stat().st_mtime
    if mtime >= head_ts:
        return
    steps = _load(plan_path).get("steps") or []
    if any(isinstance(s, dict) and s.get("status") == "doing" for s in steps):
        return
    stem = f"{datetime.fromtimestamp(mtime):%Y%m%d-%H%M%S}-plan"
    dest, i = log_dir / f"{stem}.js", 1
    while dest.exists():
        dest, i = log_dir / f"{stem}-{i}.js", i + 1
    os.replace(plan_path, dest)


def _attach(plan: dict, entry: dict) -> None:
    """Gắn vào bước "doing" đầu tiên; không có thì vào danh sách ngoài kế hoạch. Cùng file thì giữ bản mới."""
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    holder = next((s for s in steps if isinstance(s, dict) and s.get("status") == "doing"), plan)
    edits = [e for e in holder.get("edits", []) if e.get("file") != entry["file"]]
    holder["edits"] = edits + [entry]


def _copy_page(log_dir: Path) -> Path | None:
    page = log_dir / PAGE_FILE
    if not TEMPLATE.is_file() or page.is_symlink():
        return None
    data = TEMPLATE.read_bytes()
    if not page.is_file() or page.read_bytes() != data:
        tmp = log_dir / (PAGE_FILE + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, page)
    return page


async def record(cwd: Path, before: dict[str, str] | None, report: str, label: str,
                 plan_root: Path | None = None) -> str | None:
    """Ghi file đã đổi kể từ `before` vào plan.js của `plan_root` (mặc định `cwd`).

    `cwd` là nơi Codex chạy (có thể là worktree), `plan_root` là dự án người dùng đang xem.
    Trả đường dẫn trang plan-view, hoặc None nếu không ghi được.
    """
    if before is None:
        return None
    try:
        after = file_hashes(cwd, await changed_paths(cwd))
        changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
        diffs = {p: await path_diff(cwd, p) for p in changed}
        purposes = files_changed(report or "")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_dir = _log_dir(plan_root or cwd)
        head_ts = await head_time(plan_root or cwd)
        async with _lock:
            log_dir.mkdir(exist_ok=True)
            gitignore = log_dir / ".gitignore"
            if not gitignore.exists() and not gitignore.is_symlink():
                gitignore.write_text("*\n", encoding="utf-8")
            plan_path = log_dir / PLAN_FILE
            if plan_path.is_symlink():
                return None
            _archive_if_stale(log_dir, plan_path, head_ts)
            plan = _load(plan_path)
            for p in changed:
                diff, new = diffs[p]
                body = [ln for ln in diff.splitlines() if not ln.startswith(("+++", "---"))]
                _attach(plan, {
                    "file": p, "by": "codex", "label": label, "at": now, "why": _why(p, purposes),
                    "plus": sum(ln.startswith("+") for ln in body),
                    "minus": sum(ln.startswith("-") for ln in body),
                    "new": new, "truncated": len(diff) > DIFF_MAX, "diff": diff[:DIFF_MAX],
                })
                plan["touched"] = [p] + [f for f in plan.get("touched", []) if f != p]
                plan.setdefault("activity", []).insert(0, {"at": now, "file": p, "tool": f"Codex ({label})"})
            plan["activity"] = plan.get("activity", [])[:ACTIVITY_MAX]
            if changed:
                plan["updated"] = now
            _save(plan_path, plan)
            page = _copy_page(log_dir)
        return str(page) if page else None
    except Exception:  # noqa: BLE001 - hiển thị không được làm hỏng tool
        return None
