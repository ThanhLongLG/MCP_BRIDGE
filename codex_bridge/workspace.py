"""Kiểm tra thư mục làm việc và ghi log plan/báo cáo vào <working_dir>/.codex-bridge/."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .config import ALLOWED_ROOTS, LOG_DIR_NAME


def check_dir(working_dir: str) -> Path:
    path = Path(working_dir).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"Thư mục không tồn tại: {path}")
    if ALLOWED_ROOTS and not any(path == r or r in path.parents for r in ALLOWED_ROOTS):
        raise ValueError(f"{path} nằm ngoài CODEX_ALLOWED_ROOTS: {[str(r) for r in ALLOWED_ROOTS]}")
    return path


def clip(text: str, limit: int) -> str:
    """Rút gọn văn bản trả về cho Claude: giữ đầu và cuối, bỏ khúc giữa.

    Giữ phần cuối vì báo cáo của Codex để mục quan trọng nhất ở cuối
    ("Problems / questions for the planner", dòng VERDICT của reviewer).
    """
    if len(text) <= limit:
        return text
    head = limit * 2 // 5
    tail = limit - head
    cut = len(text) - head - tail
    return f"{text[:head]}\n\n[... bỏ {cut} ký tự ở giữa, bản đầy đủ trong report_log ...]\n\n{text[-tail:]}"


def save_log(cwd: Path, kind: str, content: str, ext: str = "md") -> str:
    log_dir = cwd / LOG_DIR_NAME
    log_dir.mkdir(exist_ok=True)
    gitignore = log_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{kind}.{ext}"
    (log_dir / name).write_text(content, encoding="utf-8")
    return str(log_dir / name)


def list_logs(cwd: Path, limit: int) -> list[dict]:
    log_dir = cwd / LOG_DIR_NAME
    if not log_dir.exists():
        return []
    files = sorted(log_dir.glob("*.md"), reverse=True)[:limit]
    return [{"file": f.name, "preview": f.read_text(encoding="utf-8")[:500]} for f in files]
