"""Cấu hình đọc từ biến môi trường và các hằng số dùng chung."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

# Đường dẫn tới lệnh codex (mặc định tự tìm trong PATH: codex / codex.cmd)
CODEX_BIN = os.environ.get("CODEX_BIN") or shutil.which("codex") or "codex"
# Model mặc định cho Codex (để trống = dùng model mặc định trong ~/.codex/config.toml)
DEFAULT_MODEL = os.environ.get("CODEX_MODEL") or None
# Chỉ cho phép làm việc trong các thư mục này (phân tách bằng ';' trên Windows, ':' trên Linux/Mac).
# Để trống = không giới hạn. Ví dụ: D:\Projects;D:\VideoGiaoduc
ALLOWED_ROOTS = [
    Path(p).resolve() for p in os.environ.get("CODEX_ALLOWED_ROOTS", "").split(os.pathsep) if p.strip()
]
DEFAULT_TIMEOUT = int(os.environ.get("CODEX_TIMEOUT_SEC", "1800"))
LOG_DIR_NAME = ".codex-bridge"

# Phần mở đầu gắn vào mỗi plan để Codex biết vai trò và định dạng báo cáo.
PLAN_HEADER = """You are the IMPLEMENTER. A planner (Claude) wrote the plan below after reading this codebase.
Rules:
- Follow the plan step by step. Do not add features or refactor beyond what the plan asks.
- If a step is impossible or clearly wrong, skip it and explain why in your report instead of improvising.
- Run the verification commands the plan lists (tests, lint, build) if they exist.
- Do NOT commit or push.

When finished, reply with a report in exactly this format:
## Done
- <each step and what you did>
## Files changed
- <path>: <one-line summary>
## Verification
- <command> -> <result>
## Problems / questions for the planner
- <anything unclear, skipped, or failing; write "none" if none>

===== PLAN =====
"""
