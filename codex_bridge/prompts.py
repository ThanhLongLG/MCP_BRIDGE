"""Prompt mẫu: hướng dẫn Claude quy trình lập plan cho Codex."""

from __future__ import annotations


def plan_for_codex(task: str, working_dir: str) -> str:
    """Quy trình chuẩn: Claude lập kế hoạch -> Codex làm -> Claude review."""
    return f"""Nhiệm vụ: {task}
Thư mục dự án: {working_dir}

Hãy làm theo quy trình:
1. Đọc các file liên quan để hiểu dự án (đừng sửa gì).
2. Chia nhiệm vụ thành các plan nhỏ, mỗi plan làm xong và kiểm tra được độc lập.
3. Với từng plan, gọi `codex_run_plan`. Plan phải có: Mục tiêu, Bối cảnh (file + quy ước),
   Các bước (đánh số, ghi rõ file/hàm), Tiêu chí hoàn thành, Lệnh kiểm tra.
   Viết plan bằng tiếng Anh, ngắn gọn (tốn ít token hơn); giữ nguyên tên file, tên hàm, chuỗi giao diện.
4. Gọi `codex_review_changes`, đối chiếu diff với plan.
5. Nếu sai hoặc Codex có câu hỏi -> `codex_followup` với session_id, tối đa 2 lần; sau đó hỏi người dùng.
6. Cuối cùng tóm tắt cho người dùng, bằng ngôn ngữ họ đang dùng: đã làm gì, file nào đổi, còn gì chưa xong.
"""


ALL_PROMPTS = [plan_for_codex]
