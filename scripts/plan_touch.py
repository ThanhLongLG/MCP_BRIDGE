"""Hook PostToolUse của Claude Code: ghi file vừa sửa và diff của nó vào .codex-bridge/plan.js.

Claude Code gửi JSON qua stdin sau mỗi lần Edit/Write. Script:
- thêm đường dẫn (tương đối với dự án) vào ``touched`` và ``activity``;
- lấy diff thật bằng git (so với HEAD; file chưa track thì cả file là dòng mới) và gắn vào
  bước đang ``doing`` (``steps[i].edits``), không có bước nào đang làm thì vào ``edits`` chung.
docs/plan-view.html đọc file này để tô sáng và cho bấm mở diff. Chưa có plan.js thì không làm gì.
Khi chính plan.js vừa được viết: thêm cây thư mục (``tree``) và chép bản mới nhất của trang vào cạnh nó.
Không bao giờ làm hỏng phiên làm việc: mọi lỗi đều bị nuốt, luôn thoát 0.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    from codex_bridge.redact import redact
except ImportError:  # script bị chép riêng ra ngoài repo: không che được khoá thì không ghi nội dung diff
    def redact(text: str) -> str:
        return ""

PREFIX = "window.PLAN = "
ACTIVITY_MAX = 30
DIFF_MAX = 8000  # ký tự diff giữ lại cho mỗi file, để plan.js không phình to
SIZE_MAX = 1_000_000  # ký tự cả plan.js
GIT_TIMEOUT = 5
TEMPLATE = Path(__file__).resolve().parent.parent / "docs" / "plan-view.html"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def load(path: Path) -> dict:
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("window.PLAN"):
        text = text.split("=", 1)[1].strip()
    return json.loads(text.rstrip(";").strip())


def _edits(plan: dict) -> list[dict]:
    found = list(plan.get("edits", []))
    for s in plan.get("steps", []) if isinstance(plan.get("steps"), list) else []:
        if isinstance(s, dict):
            found += s.get("edits", [])
    return [e for e in found if isinstance(e, dict)]


def dump(plan: dict) -> str:
    """Như codex_bridge.viz._dump: quá SIZE_MAX thì bỏ nội dung diff từ lần sửa cũ nhất."""
    text = PREFIX + json.dumps(plan, ensure_ascii=False, indent=2) + ";\n"
    if len(text) <= SIZE_MAX:
        return text
    extra = len(text) - SIZE_MAX
    for e in sorted(_edits(plan), key=lambda e: str(e.get("at", ""))):
        if extra <= 0:
            break
        if e.get("diff"):
            extra -= len(json.dumps(e["diff"], ensure_ascii=False))
            e.update(diff="", dropped=True, truncated=False)
    return PREFIX + json.dumps(plan, ensure_ascii=False, indent=2) + ";\n"


def save(path: Path, plan: dict) -> None:
    tmp = path.with_suffix(".js.tmp")
    tmp.write_text(dump(plan), encoding="utf-8")
    os.replace(tmp, path)


def head_time(root: Path) -> float | None:
    """Thời điểm commit HEAD (epoch giây); None nếu không có."""
    try:
        code, out = _git(root, "log", "-1", "--format=%ct")
    except (OSError, subprocess.SubprocessError):
        return None
    return float(out.strip()) if code == 0 and out.strip().isdigit() else None


def archive_if_stale(root: Path, plan_path: Path) -> bool:
    """Như codex_bridge.viz._archive_if_stale. Trả True nếu đã chuyển kế hoạch cũ đi."""
    head_ts = head_time(root)
    if head_ts is None:
        return False
    mtime = plan_path.stat().st_mtime
    if mtime >= head_ts:
        return False
    steps = load(plan_path).get("steps") or []
    if any(isinstance(s, dict) and s.get("status") == "doing" for s in steps):
        return False
    stem = f"{datetime.fromtimestamp(mtime):%Y%m%d-%H%M%S}-plan"
    dest, i = plan_path.with_name(f"{stem}.js"), 1
    while dest.exists():
        dest, i = plan_path.with_name(f"{stem}-{i}.js"), i + 1
    os.replace(plan_path, dest)
    return True


def relative(file_path: str, root: Path) -> str | None:
    """Đường dẫn tương đối dạng a/b.py; None nếu nằm ngoài dự án hoặc trong .codex-bridge/."""
    try:
        rel = Path(file_path).resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    if not rel.parts or rel.parts[0] == ".codex-bridge":
        return None
    return rel.as_posix()


def _git(root: Path, *args: str) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-c", "core.hooksPath=/dev/null", *args],
        cwd=root, capture_output=True, timeout=GIT_TIMEOUT,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    return proc.returncode, proc.stdout.decode("utf-8", errors="replace")


def file_diff(root: Path, rel: str) -> dict | None:
    """Diff của một file so với HEAD (repo chưa có commit: so với cây rỗng). None nếu không phải repo git."""
    try:
        code, _ = _git(root, "rev-parse", "--is-inside-work-tree")
        if code != 0:
            return None
        if _git(root, "check-ignore", "-q", "--", rel)[0] == 0:
            # File bị gitignore (có thể là file riêng tư): ghi nhận đã sửa, không chép nội dung.
            return {"plus": 0, "minus": 0, "new": False, "ignored": True, "truncated": False, "diff": ""}
        diff_args = ["diff", "--no-color", "--no-ext-diff"]
        code, diff = _git(root, *diff_args, "HEAD", "--", rel)
        if code != 0:
            code, diff = _git(root, *diff_args, EMPTY_TREE, "--", rel)
        new = False
        if not diff:
            _, tracked = _git(root, "ls-files", "--", rel)
            path = root / rel
            if not tracked.strip() and path.is_file():
                new = True
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                diff = f"--- /dev/null\n+++ b/{rel}\n" + "".join(f"+{line}\n" for line in lines)
    except (OSError, subprocess.SubprocessError):
        return None
    body = [ln for ln in diff.splitlines() if not ln.startswith(("+++", "---"))]
    return {
        "plus": sum(ln.startswith("+") for ln in body),
        "minus": sum(ln.startswith("-") for ln in body),
        "new": new,
        "truncated": len(diff) > DIFF_MAX,
        "diff": redact(diff[: 2 * DIFF_MAX])[:DIFF_MAX],
    }


def _norm(path: str) -> str:
    return str(path).replace("\\", "/").removeprefix("./")


TREE_DEPTH, TREE_MAX_DIRS = 3, 400


def tree_of(paths: list[str]) -> dict:
    """Như codex_bridge.viz.tree_of: {"dirs": {thư mục: số file trực tiếp}, "total": n}."""
    def count(depth: int) -> dict:
        dirs: dict = {}
        for p in paths:
            d = "/".join(_norm(p).split("/")[:-1][:depth])
            dirs[d] = dirs.get(d, 0) + 1
        return dirs

    dirs = count(TREE_DEPTH)
    if len(dirs) > TREE_MAX_DIRS:
        dirs = count(2)
    return {"dirs": dict(sorted(dirs.items())), "total": len(paths)}


def project_tree(root: Path) -> dict | None:
    """Cây thư mục từ git ls-files; None nếu không lấy được. Bỏ file rác như git.changed_paths."""
    try:
        code, out = _git(root, "ls-files")
    except (OSError, subprocess.SubprocessError):
        return None
    junk = ("__pycache__/", ".pytest_cache/")
    files = [p for p in out.splitlines() if p and not p.endswith((".pyc", ".pyo")) and not any(j in p + "/" for j in junk)]
    return tree_of(files) if code == 0 and files else None


def _attach(plan: dict, entry: dict, head_ts: float | None = None) -> None:
    """Như codex_bridge.viz._attach: bước "doing" đầu tiên, trừ khi nó đã bị bỏ quên (có commit sau
    `since`) thì vào ngoài kế hoạch với `stale_step`; file không có trong `files` của bước → `off_step`."""
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    step = next((s for s in steps if isinstance(s, dict) and s.get("status") == "doing"), None)
    holder = plan
    if step is not None:
        since = step.setdefault("since", time.time())
        if head_ts is not None and isinstance(since, (int, float)) and since < head_ts:
            entry["stale_step"] = str(step.get("text", ""))[:120]
        else:
            holder = step
            files = {_norm(f) for f in step.get("files", []) if isinstance(f, str)}
            if files and _norm(entry["file"]) not in files:
                entry["off_step"] = True
    edits = [e for e in holder.get("edits", []) if e.get("file") != entry["file"]]
    holder["edits"] = edits + [entry]


def copy_page(log_dir: Path) -> None:
    """Như codex_bridge.viz._copy_page: trang cạnh plan.js luôn là bản mới nhất."""
    page = log_dir / TEMPLATE.name
    if not TEMPLATE.is_file() or log_dir.is_symlink() or page.is_symlink():
        return
    data = TEMPLATE.read_bytes()
    if not page.is_file() or page.read_bytes() != data:
        tmp = page.with_suffix(".html.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, page)


def plan_written(root: Path, plan_path: Path) -> bool:
    """Claude vừa viết plan.js: bản mới chưa có cây thư mục, thêm ngay để trang không trống khung thư mục
    (trước đây phải đợi lần sửa code đầu tiên; sửa bằng shell thì không bao giờ có)."""
    copy_page(plan_path.parent)
    if "tree" in load(plan_path):
        return False
    tree = project_tree(root)
    if not tree:
        return False
    plan = load(plan_path)
    plan["tree"] = tree
    save(plan_path, plan)
    return True


def record(event: dict, root: Path, now: str) -> bool:
    plan_path = root / ".codex-bridge" / "plan.js"
    if not plan_path.is_file() or plan_path.is_symlink():
        return False
    tool_input = event.get("tool_input") or {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if target and Path(str(target)).resolve() == plan_path.resolve():
        return plan_written(root, plan_path)
    rel = relative(str(target), root) if target else None
    if not rel:
        return False
    if archive_if_stale(root, plan_path):
        return False  # việc trước đã xong; chờ Claude viết kế hoạch mới

    # Chạy git trước, đọc plan.js sau: server có thể đang ghi tiến độ vào cùng file mỗi vài giây.
    diff, head_ts = file_diff(root, rel), head_time(root)
    tree = None if "tree" in load(plan_path) else project_tree(root)  # server làm mới mỗi khi Codex chạy
    plan = load(plan_path)
    touched = [f for f in plan.get("touched", []) if f != rel]
    plan["touched"] = [rel] + touched
    activity = plan.get("activity", [])
    activity.insert(0, {"at": now, "file": rel, "tool": str(event.get("tool_name", ""))})
    plan["activity"] = activity[:ACTIVITY_MAX]
    if diff is not None:
        _attach(plan, {"file": rel, "by": "claude", "at": now, **diff}, head_ts)
    if tree:
        plan["tree"] = tree
    plan["updated"] = now
    save(plan_path, plan)
    return True


def main() -> int:
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())
        record(event, root, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    except Exception:  # noqa: BLE001 - hook không được làm gián đoạn Claude
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
