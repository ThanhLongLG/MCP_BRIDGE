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
| `codex_review_changes(working_dir, paths)` | Lấy `git diff HEAD` (kể cả thay đổi đã stage) + file mới để Claude review, bỏ qua file rác như `__pycache__/`. Diff dài quá thì chỉ trả thống kê; xem tiếp từng file bằng `paths` |
| `codex_history(working_dir)` | Xem lại các plan/báo cáo đã lưu |
| `codex_run_team(goal, plan, working_dir, verify_cmd, ...)` | Giao cho **nhóm Codex chia vai** và tự lặp tới khi đạt (xem bên dưới) |
| `codex_run_parallel(tasks, working_dir, max_parallel)` | Chạy **nhiều việc độc lập cùng lúc**, mỗi việc một git worktree + nhánh `codex/<tên>` |
| `codex_review_branch(working_dir, branch, paths)` | Diff của một nhánh `codex/*` so với HEAD, như xem một PR (dài quá thì giống trên) |
| `codex_worktree_cleanup(working_dir, names, force)` | Gỡ các worktree `codex/*` (giữ nhánh) |
| Prompt `plan_for_codex` | Quy trình mẫu: lập plan → giao → review → sửa |

Mọi plan và báo cáo được lưu vào `<dự án>/.codex-bridge/` (đã tự gitignore).

**Tiết kiệm ngữ cảnh của Claude:** Codex được dặn báo cáo ngắn (mỗi mục tối đa 5 dòng, không dán code). Báo cáo trả về cho Claude tối đa 2.000 ký tự: dài hơn thì bỏ khúc giữa, giữ phần đầu và phần cuối (nơi có câu hỏi cho người lập plan và dòng `VERDICT`); bản đầy đủ ở `report_log`. Diff quá 12.000 ký tự thì chỉ trả `diff_stat`.

**Model và mức suy luận:** mặc định bridge không truyền gì, Codex dùng cấu hình của nó (model mới nhất, effort thường là `medium`). Muốn khác thì nói với Claude, ví dụ "dùng effort high". Các tool chạy Codex nhận `model` và `reasoning_effort`; `codex_run_team` / `codex_run_parallel` nhận thêm `role_settings` để chọn riêng cho từng vai, ví dụ reviewer `low`, implementer `high`. Ưu tiên: cài riêng của vai > tham số của lần gọi > biến môi trường > mặc định của Codex.

**Gemini làm reviewer (tuỳ chọn):** nếu máy có [Antigravity CLI](https://antigravity.google) (`agy`, đã đăng nhập), `role_settings={"reviewer": {"engine": "agy", "model": "gemini-4-carbon-medium"}}` để Gemini soát code Codex viết (model khác thường bắt được lỗi khác). agy luôn chạy chỉ đọc (`--mode=plan --sandbox`), chỉ dùng được cho vai reviewer, không lấy `model`/`reasoning_effort` chung của Codex; xem tên model bằng `agy models`. agy lỗi hoặc hết hạn mức thì vòng đó tự dùng Codex.

## Cài đặt

Đã thử trên Windows. Các lệnh dưới đây tự lấy đường dẫn của thư mục đang đứng, nên repo đặt ở đâu cũng được; chỉ cần thay `<thư mục dự án>` bằng thư mục chứa các dự án bạn muốn Codex làm việc (ví dụ `D:\Projects` hoặc `~/projects`).

1. **Cài Codex CLI và đăng nhập**
   ```powershell
   npm install -g @openai/codex
   codex login
   codex exec "say hi"      # thử xem chạy được không
   ```
2. **Tải repo và cài thư viện Python** (Python 3.10+)
   ```powershell
   git clone https://github.com/ThanhLongLG/MCP_BRIDGE.git codex-bridge
   cd codex-bridge
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```
   macOS/Linux: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
3. **Đăng ký với Claude Code** (chạy ngay trong thư mục `codex-bridge`)

   Windows (PowerShell):
   ```powershell
   claude mcp add codex-bridge --scope user -e CODEX_ALLOWED_ROOTS="<thư mục dự án>" -- "$PWD\.venv\Scripts\python.exe" "$PWD\server.py"
   claude mcp list
   ```
   macOS/Linux (chưa thử):
   ```bash
   claude mcp add codex-bridge --scope user -e CODEX_ALLOWED_ROOTS="<thư mục dự án>" -- "$PWD/.venv/bin/python" "$PWD/server.py"
   ```
   `claude mcp list` phải thấy `codex-bridge` ở trạng thái connected. Nếu dời thư mục repo đi chỗ khác thì phải đăng ký lại.

   **Hoặc với Claude Desktop**: mở `%APPDATA%\Claude\claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`), thay `<repo>` bằng đường dẫn đầy đủ tới thư mục `codex-bridge` trên máy bạn. Trong JSON, dấu `\` của Windows phải viết thành `\\`.
   ```json
   {
     "mcpServers": {
       "codex-bridge": {
         "command": "<repo>\\.venv\\Scripts\\python.exe",
         "args": ["<repo>\\server.py"],
         "env": { "CODEX_ALLOWED_ROOTS": "<thư mục dự án>" }
       }
     }
   }
   ```
   rồi khởi động lại Claude Desktop.

## Biến môi trường (tuỳ chọn)

| Biến | Ý nghĩa |
|---|---|
| `CODEX_BIN` | Đường dẫn tới codex nếu không có trong PATH, ví dụ `C:\Users\<tên>\AppData\Roaming\npm\codex.cmd` |
| `CODEX_MODEL` | Model mặc định cho Codex. Để trống = model mặc định của Codex (thường là mới nhất) |
| `CODEX_REASONING_EFFORT` | Mức suy luận mặc định (`low`, `medium`, `high`...). Để trống = theo cấu hình Codex (thường là `medium`) |
| `CODEX_ALLOWED_ROOTS` | Chỉ cho Codex làm việc trong các thư mục này (cách nhau bằng `;`) — **nên đặt** |
| `CODEX_TIMEOUT_SEC` | Thời gian tối đa mỗi lần chạy, mặc định 1800. Hết giờ hoặc bạn bấm huỷ (Esc) thì Codex bị dừng hẳn, kể cả tiến trình con (`codex.cmd` -> `node`). Phần đã làm vẫn còn; nếu có `session_id` thì `codex_followup` để làm tiếp |
| `CODEX_VERIFY_TIMEOUT_SEC` | Thời gian tối đa cho một lần chạy lệnh kiểm tra của `codex_run_team`, mặc định 300 |
| `CODEX_VERIFY_ALLOW` | Chương trình được dùng làm lệnh kiểm tra, cách nhau bằng dấu phẩy. Mặc định: `pytest,python,python3,py,npm,npx,node,pnpm,yarn,ffprobe,make,cargo,go,dotnet,mvn,gradle` |
| `CODEX_TEAM_MAX_SEC` | Ngân sách thời gian cho cả một lần chạy nhóm, mặc định 3600 |
| `CODEX_MAX_PARALLEL` | Số Codex chạy cùng lúc trong `codex_run_parallel`, mặc định 2 |
| `CODEX_LOG_KEEP` | Số file log mới nhất giữ nguyên trong `.codex-bridge/`, mặc định 50; cũ hơn được nén vào `archive-YYYYMM.zip` |
| `AGY_BIN` / `AGY_MODEL` | Đường dẫn lệnh `agy` và model mặc định cho reviewer chạy bằng agy (để trống = mặc định của agy) |
| `CODEX_LOG_MAX_MB` | Tổng dung lượng tối đa của các file nén log, mặc định 50; vượt thì xoá file nén cũ nhất (luôn giữ file mới nhất) |

## Cách dùng

Trong Claude Code, tại thư mục dự án:

> Thêm chức năng xuất báo cáo tồn kho ra CSV. Bạn lập kế hoạch rồi giao cho Codex làm qua codex-bridge, review xong thì báo mình.

Hoặc dùng prompt có sẵn: gõ `/` rồi chọn `plan_for_codex`.

### Nhóm Codex chia vai: `codex_run_team`

```
implementer làm theo plan ─► tester viết test ─► server chạy verify_cmd ─► reviewer đọc diff
        ▲                                                                       │
        └──────── chưa đạt: sửa trong cùng phiên (tối đa max_rounds vòng) ◄─────┘
```

- **implementer** (`workspace-write`): làm theo plan. **tester** (`workspace-write`): chỉ được viết file test, tối đa 10 test; đụng file nguồn là dừng. **reviewer** (`read-only`): đọc diff, kết thúc bằng `VERDICT: APPROVE` hoặc `VERDICT: CHANGES_REQUESTED`.
- `verify_cmd` là **một lệnh bất kỳ**, exit code 0 là đạt: `pytest -q`, `npm test`, `python scripts/check_video.py`... Server tự chạy lệnh này (không qua shell, không tốn lượt Codex), chỉ trả 60 dòng cuối; log đầy đủ ở `.codex-bridge/*-verify-*.log`.
- `quick_verify_cmd` (tuỳ chọn): lệnh nhanh cho mỗi vòng; đạt rồi mới chạy `verify_cmd` đầy đủ một lần.
- Reviewer **chỉ chạy khi `verify_cmd` đã đạt**: test còn fail thì implementer sửa theo lỗi test luôn, không tốn lượt review.
- Tự dừng khi: đạt, hết `max_rounds` (3), hết `max_codex_calls` (8, tính cả lượt agy), quá giờ, implementer không đổi gì, hoặc lỗi lặp lại y hệt. Lý do nằm ở trường `status`.
- Mỗi vòng tốn tối đa 2 lượt (reviewer + implementer sửa). Tắt `write_tests` / `review` để tiết kiệm.
- Kết quả trả về gọn: chỉ bước cuối và lần review cuối có báo cáo đầy đủ; các bước khác (và mỗi việc của `codex_run_parallel`) chỉ có `brief` là mục câu hỏi/lỗi, bản đầy đủ ở `report_log`.

### Chạy song song: `codex_run_parallel`

```
ban-hang/                       main (không bị đụng vào)
ban-hang.codex-wt/dang-nhap/   nhánh codex/dang-nhap  ◄── Codex 1 ┐ cùng lúc
ban-hang.codex-wt/xuat-csv/    nhánh codex/xuat-csv   ◄── Codex 2 ┘ (tối đa CODEX_MAX_PARALLEL)
```

- Chỉ dùng cho các việc **độc lập** (không sửa chung file). Worktree tạo từ commit cuối (HEAD), nên thay đổi chưa commit ở thư mục chính không có trong đó.
- Việc nào có `verify_cmd` thì chạy bằng nhóm vai như `codex_run_team`; không có thì một Codex.
- Kết quả mỗi việc được commit lên nhánh riêng (`chore(codex): <tên>`). `overlapping_files` báo file bị nhiều việc cùng sửa (nguy cơ xung đột khi merge).
- **Server không merge.** Review bằng `codex_review_branch`, tự merge nhánh đạt, rồi `codex_worktree_cleanup`.
- Chạy song song **nhanh hơn nhưng không rẻ hơn**: các Codex dùng chung hạn mức của tài khoản đang đăng nhập.

Để Claude luôn làm theo quy trình này, chép đoạn trong `CLAUDE.md.example` vào `CLAUDE.md` của dự án.

## Cấu trúc mã nguồn

```
server.py                 điểm chạy: tạo server rồi mcp.run() qua stdio
codex_bridge/
  config.py               biến môi trường (CODEX_*), PLAN_HEADER
  workspace.py            kiểm tra thư mục, ghi/đọc log trong .codex-bridge/
  process.py              chạy tiến trình con có stdin + timeout; hết giờ/huỷ thì dừng cả cây tiến trình
  git.py                  git status / diff (chỉ đọc), dấu vân tay thay đổi
  codex.py                gọi `codex exec`, đọc JSONL  ← phần duy nhất phụ thuộc Codex
  agy.py                  gọi Antigravity CLI (Gemini) chỉ đọc, cho vai reviewer
  roles.py                các vai (implementer, tester, reviewer): lời dặn + sandbox
  verify.py               chạy lệnh kiểm tra bất kỳ, rút gọn output
  team.py                 vòng lặp nhiều vai và các rào chắn
  worktree.py             tạo / commit / gỡ git worktree cho từng việc
  parallel.py             chạy nhiều việc cùng lúc, báo file trùng
  tools.py                8 tool MCP, chỉ ghép các phần trên
tests/                    test bằng Codex giả (không tốn hạn mức)
  prompts.py              prompt plan_for_codex
  app.py                  tạo FastMCP, đăng ký tool + prompt
```

Chạy test: `.venv\Scripts\pip install -r requirements-dev.txt` rồi `.venv\Scripts\python -m pytest -q`.

Muốn thêm một vai mới: thêm một `Role` vào `roles.py`. Muốn thêm một agent khác (ví dụ Gemini CLI): viết thêm một file cạnh `codex.py`, rồi gọi nó trong `tools.py`.

## Lưu ý an toàn

- Sandbox mặc định là `workspace-write` (Codex chỉ sửa được trong thư mục dự án). Server **không** cho dùng `danger-full-access`.
- Codex được dặn không commit/push. Bạn vẫn nên dùng git để dễ hoàn tác: `git checkout .`
- Mỗi lần chạy Codex tốn hạn mức tài khoản OpenAI của bạn.
- **Lệnh kiểm tra (`verify_cmd`) chạy ngoài sandbox, với quyền của bạn**, trên code mà Codex vừa viết (test, `conftest.py`, script...). `CODEX_VERIFY_ALLOW` chỉ chặn nhầm chương trình chứ không phải rào bảo mật: `python`, `node`, `npx` vốn chạy được code bất kỳ. Chỉ dùng `codex_run_team` / `codex_run_parallel` trên dự án bạn sẵn sàng chạy test.
- Server coi Codex, agy và nội dung chúng trả về là không tin cậy:
  - `session_id`, tên model, tên nhánh bắt đầu bằng `-` bị từ chối (không thể biến thành cờ của CLI, ví dụ cờ tắt sandbox).
  - Commit lên nhánh `codex/*` **không chạy git hook** (kể cả husky/pre-commit), vì Codex sửa được hook nằm trong repo.
  - `.codex-bridge/` là symlink/junction thì server từ chối ghi log; file log là symlink thì bị bỏ qua.
  - Output của tiến trình con giữ tối đa 16 MB mỗi luồng (bỏ khúc giữa); `timeout_sec`, `max_chars`, `limit`, `max_parallel` bị kẹp trong khoảng hợp lý.
- Nên đặt `CODEX_ALLOWED_ROOTS`: để trống thì server nhận mọi thư mục.

## Giấy phép

MIT — xem file [LICENSE](LICENSE).
