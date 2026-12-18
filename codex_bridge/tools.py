"""Các tool MCP mà Claude gọi. Chỉ ghép các phần lại, không chứa logic riêng."""

from __future__ import annotations

from typing import Literal

from .codex import codex_exec
from .config import DEFAULT_TIMEOUT, PLAN_HEADER
from .git import git_diff, git_summary
from .workspace import check_dir, list_logs, save_log


async def codex_run_plan(
    plan: str,
    working_dir: str,
    sandbox: Literal["read-only", "workspace-write"] = "workspace-write",
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
) -> dict:
    """Giao một kế hoạch cho Codex CLI thực hiện trong `working_dir` và chờ kết quả.

    Viết `plan` như giao việc cho một lập trình viên giỏi nhưng chưa biết dự án:
    mục tiêu, bối cảnh (file liên quan, quy ước code), các bước đánh số với đường dẫn file cụ thể,
    tiêu chí hoàn thành và lệnh kiểm tra (test/build). Một plan = một việc nhỏ, rõ ràng.

    Trả về báo cáo của Codex, `session_id` (dùng cho codex_followup), và danh sách file thay đổi.
    Sau đó nên gọi `codex_review_changes` để tự kiểm tra diff trước khi báo người dùng.
    sandbox="read-only" dùng khi chỉ muốn Codex phân tích, không sửa file.
    """
    cwd = check_dir(working_dir)
    plan_path = save_log(cwd, "plan", plan)
    result = await codex_exec(PLAN_HEADER + plan, cwd, sandbox, model, timeout_sec)
    result["report_log"] = save_log(cwd, "report", result["codex_report"])
    result["plan_log"] = plan_path
    result.update(await git_summary(cwd))
    return result


async def codex_followup(
    session_id: str,
    message: str,
    working_dir: str,
    sandbox: Literal["read-only", "workspace-write"] = "workspace-write",
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
) -> dict:
    """Gửi phản hồi/chỉnh sửa tiếp cho Codex trong CÙNG phiên (Codex nhớ ngữ cảnh trước đó).

    Dùng sau khi review diff: nêu cụ thể chỗ sai (file, dòng, lý do) và việc cần sửa,
    hoặc trả lời câu hỏi trong mục "Problems / questions for the planner" của báo cáo.
    Nếu codex_run_plan đã chọn `model`, truyền lại cùng model để Codex không đổi model giữa chừng.
    """
    cwd = check_dir(working_dir)
    save_log(cwd, "followup", message)
    result = await codex_exec(message, cwd, sandbox, model, timeout_sec, resume_session=session_id)
    result["report_log"] = save_log(cwd, "report", result["codex_report"])
    result.update(await git_summary(cwd))
    return result


async def codex_review_changes(working_dir: str, max_chars: int = 40000) -> dict:
    """Lấy git diff hiện tại (kể cả file mới chưa track) để Claude review việc Codex đã làm."""
    return await git_diff(check_dir(working_dir), max_chars)


async def codex_history(working_dir: str, limit: int = 10) -> list[dict]:
    """Liệt kê các plan/báo cáo gần đây trong <working_dir>/.codex-bridge/ (mới nhất trước)."""
    return list_logs(check_dir(working_dir), limit)


ALL_TOOLS = [codex_run_plan, codex_followup, codex_review_changes, codex_history]
