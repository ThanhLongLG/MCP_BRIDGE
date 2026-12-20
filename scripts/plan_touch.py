"""Hook PostToolUse của Claude Code: ghi file vừa sửa và diff của nó vào .codex-bridge/plan.js.

Claude Code gửi JSON qua stdin sau mỗi lần Edit/Write. Script:
- thêm đường dẫn (tương đối với dự án) vào ``touched`` và ``activity``;
- lấy diff thật bằng git (so với HEAD; file chưa track thì cả file là dòng mới) và gắn vào
  bước đang ``doing`` (``steps[i].edits``), không có bước nào đang làm thì vào ``edits`` chung.
docs/plan-view.html đọc file này để tô sáng và cho bấm mở diff. Chưa có plan.js thì không làm gì.
Không bao giờ làm hỏng phiên làm việc: mọi lỗi đều bị nuốt, luôn thoát 0.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PREFIX = "window.PLAN = "
ACTIVITY_MAX = 30
DIFF_MAX = 8000  # ký tự diff giữ lại cho mỗi file, để plan.js không phình to
GIT_TIMEOUT = 5
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def load(path: Path) -> dict:
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("window.PLAN"):
        text = text.split("=", 1)[1].strip()
    return json.loads(text.rstrip(";").strip())


def save(path: Path, plan: dict) -> None:
    tmp = path.with_suffix(".js.tmp")
    tmp.write_text(PREFIX + json.dumps(plan, ensure_ascii=False, indent=2) + ";\n", encoding="utf-8")
    os.replace(tmp, path)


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
        ["git", "-c", "core.quotepath=off", *args],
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
        "diff": diff[:DIFF_MAX],
    }


def _attach(plan: dict, entry: dict) -> None:
    """Gắn vào bước đang làm (bước "doing" đầu tiên); không có thì vào danh sách ngoài kế hoạch."""
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    target = next((s for s in steps if isinstance(s, dict) and s.get("status") == "doing"), None)
    holder = target if target is not None else plan
    edits = [e for e in holder.get("edits", []) if e.get("file") != entry["file"]]
    holder["edits"] = edits + [entry]


def record(event: dict, root: Path, now: str) -> bool:
    plan_path = root / ".codex-bridge" / "plan.js"
    if not plan_path.is_file() or plan_path.is_symlink():
        return False
    tool_input = event.get("tool_input") or {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    rel = relative(str(target), root) if target else None
    if not rel:
        return False

    plan = load(plan_path)
    touched = [f for f in plan.get("touched", []) if f != rel]
    plan["touched"] = [rel] + touched
    activity = plan.get("activity", [])
    activity.insert(0, {"at": now, "file": rel, "tool": str(event.get("tool_name", ""))})
    plan["activity"] = activity[:ACTIVITY_MAX]
    diff = file_diff(root, rel)
    if diff is not None:
        _attach(plan, {"file": rel, "by": "claude", "at": now, **diff})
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
