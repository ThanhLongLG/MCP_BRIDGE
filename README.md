# codex-bridge — Claude lập kế hoạch, Codex thực hiện

MCP server nhỏ (Python) để **Claude** (Claude Code hoặc Claude Desktop) giao việc cho **Codex CLI**:

```
Bạn ──► Claude: đọc code, chia việc, viết plan
            │  codex_run_plan(plan)
            ▼
         Codex: sửa code, chạy test, viết báo cáo  ──► .codex-bridge/*.md
            │  báo cáo + session_id + file thay đổi
            ▼
        Claude: codex_review_changes → OK? → báo bạn
                                  └─ sai → codex_followup(session_id, "sửa chỗ X…")
```

## Tools

| Tool | Việc làm |
|---|---|
| `codex_run_plan(plan, working_dir, sandbox, model)` | Gửi plan cho Codex (`codex exec`), chờ xong, trả về báo cáo + `session_id` + file đã đổi |
| `codex_followup(session_id, message, working_dir, model)` | Nhắn tiếp trong cùng phiên Codex (`codex exec resume`); truyền lại `model` nếu lần đầu có chọn |
| `codex_review_changes(working_dir)` | Lấy `git diff HEAD` (kể cả thay đổi đã stage) + file mới để Claude review, bỏ qua file rác như `__pycache__/` |
| `codex_history(working_dir)` | Xem lại các plan/báo cáo đã lưu |
| Prompt `plan_for_codex` | Quy trình mẫu: lập plan → giao → review → sửa |

Mọi plan và báo cáo được lưu vào `<dự án>/.codex-bridge/` (đã tự gitignore).

## Cài đặt (Windows)

1. **Cài Codex CLI và đăng nhập**
   ```powershell
   npm install -g @openai/codex
   codex login
   codex exec "say hi"      # thử xem chạy được không
   ```
2. **Cài thư viện Python** (Python 3.10+)
   ```powershell
   cd D:\HOC\codex-bridge
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```
3. **Đăng ký với Claude Code**
   ```powershell
   claude mcp add codex-bridge --scope user -- D:\HOC\codex-bridge\.venv\Scripts\python.exe D:\HOC\codex-bridge\server.py
   claude mcp list
   ```
   **Hoặc với Claude Desktop**: mở `%APPDATA%\Claude\claude_desktop_config.json`:
   ```json
   {
     "mcpServers": {
       "codex-bridge": {
         "command": "D:\\HOC\\codex-bridge\\.venv\\Scripts\\python.exe",
         "args": ["D:\\HOC\\codex-bridge\\server.py"],
         "env": { "CODEX_ALLOWED_ROOTS": "D:\\HOC" }
       }
     }
   }
   ```
   rồi khởi động lại Claude Desktop.

## Biến môi trường (tuỳ chọn)

| Biến | Ý nghĩa |
|---|---|
| `CODEX_BIN` | Đường dẫn tới codex nếu không có trong PATH, ví dụ `C:\Users\<tên>\AppData\Roaming\npm\codex.cmd` |
| `CODEX_MODEL` | Model mặc định cho Codex |
| `CODEX_ALLOWED_ROOTS` | Chỉ cho Codex làm việc trong các thư mục này (cách nhau bằng `;`) — **nên đặt** |
| `CODEX_TIMEOUT_SEC` | Thời gian tối đa mỗi lần chạy, mặc định 1800 |

## Cách dùng

Trong Claude Code, tại thư mục dự án:

> Thêm chức năng xuất báo cáo tồn kho ra CSV. Bạn lập kế hoạch rồi giao cho Codex làm qua codex-bridge, review xong thì báo mình.

Hoặc dùng prompt có sẵn: gõ `/` rồi chọn `plan_for_codex`.

Để Claude luôn làm theo quy trình này, chép đoạn trong `CLAUDE.md.example` vào `CLAUDE.md` của dự án.

## Cấu trúc mã nguồn

```
server.py                 điểm chạy: tạo server rồi mcp.run() qua stdio
codex_bridge/
  config.py               biến môi trường (CODEX_*), PLAN_HEADER
  workspace.py            kiểm tra thư mục, ghi/đọc log trong .codex-bridge/
  process.py              chạy tiến trình con có stdin + timeout
  git.py                  git status / diff (chỉ đọc)
  codex.py                gọi `codex exec`, đọc JSONL  ← phần duy nhất phụ thuộc Codex
  tools.py                4 tool MCP, chỉ ghép các phần trên
  prompts.py              prompt plan_for_codex
  app.py                  tạo FastMCP, đăng ký tool + prompt
```

Muốn thêm một agent khác (ví dụ Gemini CLI): viết thêm một file cạnh `codex.py`, rồi gọi nó trong `tools.py`.

## Lưu ý an toàn

- Sandbox mặc định là `workspace-write` (Codex chỉ sửa được trong thư mục dự án). Server **không** cho dùng `danger-full-access`.
- Codex được dặn không commit/push. Bạn vẫn nên dùng git để dễ hoàn tác: `git checkout .`
- Mỗi lần chạy Codex tốn hạn mức tài khoản OpenAI của bạn.

## Giấy phép

MIT — xem file [LICENSE](LICENSE).
