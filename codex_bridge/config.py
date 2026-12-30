"""Cấu hình đọc từ biến môi trường và các hằng số dùng chung."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

# Đường dẫn tới lệnh codex (mặc định tự tìm trong PATH: codex / codex.cmd)
CODEX_BIN = os.environ.get("CODEX_BIN") or shutil.which("codex") or "codex"
# Model mặc định cho Codex (để trống = dùng model mặc định trong ~/.codex/config.toml)
DEFAULT_MODEL = os.environ.get("CODEX_MODEL") or None
# Antigravity CLI (agy, Gemini): dùng cho reviewer hoặc implementer khi role_settings chọn engine="agy".
AGY_BIN = os.environ.get("AGY_BIN") or shutil.which("agy") or "agy"
# Model cho agy, ví dụ gemini-4-carbon-medium (xem `agy models`). Để trống = mặc định của agy.
AGY_MODEL = os.environ.get("AGY_MODEL") or None
# Mức suy luận mặc định (low, medium, high...). Để trống = theo cấu hình của Codex.
DEFAULT_EFFORT = os.environ.get("CODEX_REASONING_EFFORT") or None
# Chỉ cho phép làm việc trong các thư mục này (phân tách bằng ';' trên Windows, ':' trên Linux/Mac).
# Để trống = không giới hạn. Ví dụ: D:\Projects;D:\VideoGiaoduc
ALLOWED_ROOTS = [
    Path(p).resolve() for p in os.environ.get("CODEX_ALLOWED_ROOTS", "").split(os.pathsep) if p.strip()
]
DEFAULT_TIMEOUT = int(os.environ.get("CODEX_TIMEOUT_SEC", "1800"))
LOG_DIR_NAME = ".codex-bridge"
# Giữ LOG_KEEP file log mới nhất ở dạng thường; cũ hơn thì nén vào archive-YYYYMM.zip.
# Chỉ khi các file nén vượt LOG_MAX_MB mới xoá file nén cũ nhất (luôn giữ file nén mới nhất).
LOG_KEEP = int(os.environ.get("CODEX_LOG_KEEP", "50"))
LOG_MAX_MB = float(os.environ.get("CODEX_LOG_MAX_MB", "50"))
# Giới hạn những gì trả về cho Claude (mỗi ký tự đều vào ngữ cảnh của Claude).
REPORT_CHARS = 2000  # mỗi báo cáo Codex; bản đầy đủ nằm trong log
FILES_MAX = 100  # số file tối đa trong mỗi danh sách trả về (Codex tạo hàng nghìn file cũng không tràn ngữ cảnh)
DIFF_CHARS = 12000  # diff dài hơn thì codex_review_* chỉ trả thống kê, Claude xem tiếp theo `paths`

# Phần mở đầu gắn vào mỗi plan để Codex biết vai trò và định dạng báo cáo.
PLAN_HEADER = """You are the IMPLEMENTER. A planner (Claude) wrote the plan below after reading this codebase.
Rules:
- Follow the plan step by step. Do not add features or refactor beyond what the plan asks.
- If a step is impossible or clearly wrong, skip it and explain why in your report instead of improvising.
- Run the verification commands the plan lists (tests, lint, build) if they exist.
- Do NOT commit or push.

When finished, reply with a SHORT report in exactly this format: at most 5 bullets per section,
one line each; no code, no diffs, no pasted command output (the planner reads the diff itself).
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

# ---------------------------------------------------------------------------
# Chạy theo nhóm (codex_run_team)
# ---------------------------------------------------------------------------
# Thời gian tối đa cho MỘT lần chạy lệnh kiểm tra (test, build, ffprobe, ...).
VERIFY_TIMEOUT = int(os.environ.get("CODEX_VERIFY_TIMEOUT_SEC", "300"))
# Chương trình được phép dùng làm lệnh kiểm tra (so với tên file, bỏ .exe/.cmd/.bat).
VERIFY_ALLOW = [
    p.strip().lower()
    for p in os.environ.get(
        "CODEX_VERIFY_ALLOW",
        "pytest,python,python3,py,npm,npx,node,pnpm,yarn,ffprobe,make,cargo,go,dotnet,mvn,gradle",
    ).split(",")
    if p.strip()
]
# Số dòng cuối của output kiểm tra trả về cho Claude (log đầy đủ nằm trong .codex-bridge/).
VERIFY_TAIL_LINES = 60
TEAM_MAX_ROUNDS = 3
TEAM_MAX_CODEX_CALLS = 8
TEAM_MAX_NEW_TESTS = 10
TEAM_MAX_VISUAL_ROUNDS = 3  # trần của `visual_rounds`: mỗi vòng xem hình tốn thêm một lượt implementer
# Ngân sách thời gian cho cả một lần chạy nhóm: hết giờ thì không bắt đầu bước mới.
TEAM_MAX_SEC = int(os.environ.get("CODEX_TEAM_MAX_SEC", "3600"))

# ---------------------------------------------------------------------------
# Chạy song song (codex_run_parallel)
# ---------------------------------------------------------------------------
# Số Codex chạy cùng lúc. Tất cả dùng chung hạn mức của tài khoản đang đăng nhập.
MAX_PARALLEL = int(os.environ.get("CODEX_MAX_PARALLEL", "2"))
# Mốc mỗi vòng của codex_run_team: giữ của ngần này lần chạy; thư mục lớn hơn mức MB thì không chụp.
CHECKPOINT_RUNS = 5
CHECKPOINT_MAX_MB = 200
MAX_PARALLEL_TASKS = 6  # số việc tối đa trong một lần gọi
