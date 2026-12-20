"""Hook PostToolUse của Claude Code: ghi file vừa sửa vào .codex-bridge/plan.js.

Claude Code gửi JSON qua stdin sau mỗi lần Edit/Write. Script thêm đường dẫn
(tương đối với dự án) vào ``touched`` và ``activity`` của plan.js để
docs/plan-view.html tô sáng. Chưa có plan.js thì không làm gì.
Không bao giờ làm hỏng phiên làm việc: mọi lỗi đều bị nuốt, luôn thoát 0.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

PREFIX = "window.PLAN = "
ACTIVITY_MAX = 30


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
