"""
codex-bridge: MCP server để Claude lập kế hoạch và giao việc cho Codex CLI thực hiện.

Luồng làm việc:
  1. Claude đọc code, viết kế hoạch (plan) chi tiết.
  2. Claude gọi tool `codex_run_plan`  -> Codex thực hiện plan, trả về báo cáo + session_id.
  3. Claude gọi `codex_review_changes` -> xem git diff để review.
  4. Nếu cần sửa, Claude gọi `codex_followup` với session_id -> Codex tiếp tục trong cùng phiên.

Mã nguồn nằm trong package codex_bridge/ (xem README, mục "Cấu trúc mã nguồn").

Chạy:  python server.py   (Claude Code / Claude Desktop sẽ tự khởi động qua stdio)
"""

from codex_bridge.app import create_app

mcp = create_app()

if __name__ == "__main__":
    mcp.run()  # stdio
