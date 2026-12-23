# codex-bridge: Claude lập kế hoạch, Codex thực hiện

MCP server nhỏ viết bằng Python, giúp **Claude** (Claude Code hoặc Claude Desktop) giao việc viết code cho **Codex CLI**:

```
Bạn ──► Claude: đọc code, chia việc, viết plan
            │  codex_run_plan(plan)
            ▼
         Codex: sửa code, chạy test, viết báo cáo ──► .codex-bridge/*.md
            │  báo cáo + session_id + danh sách file đã đổi
            ▼
        Claude: codex_review_changes → đúng? → báo bạn
                                    └─ sai → codex_followup(session_id, "sửa chỗ X…")
```

Claude làm phần cần suy nghĩ (hiểu dự án, chia việc, review), Codex làm phần gõ code. Bạn chỉ cần nói với Claude bằng lời thường; Claude tự gọi các tool.

**Mục lục:** [Cài đặt](#cài-đặt) · [Dùng thử](#dùng-thử) · [Chọn cách giao việc](#chọn-cách-giao-việc) · [Tuỳ chỉnh](#tuỳ-chỉnh-model-mức-suy-luận-gemini) · [Kết quả và log](#kết-quả-và-log) · [Plan view](#xem-tiến-độ-bằng-hình-plan-view) · [Danh sách tool](#danh-sách-tool) · [Biến môi trường](#biến-môi-trường) · [An toàn](#an-toàn) · [Xử lý sự cố](#xử-lý-sự-cố) · [Phát triển](#phát-triển)

---

## Cài đặt

Cần có: **Python 3.10+**, **Node.js** (để cài Codex CLI), **git**, và Claude Code hoặc Claude Desktop. Đã dùng thật trên Windows; macOS/Linux chạy được theo lệnh tương ứng nhưng chưa thử kỹ.

### 1. Cài Codex CLI và đăng nhập

```powershell
npm install -g @openai/codex
codex login
codex exec "say hi"      # thấy Codex trả lời là được
```

### 2. Tải repo và cài thư viện

```powershell
git clone https://github.com/ThanhLongLG/MCP_BRIDGE.git codex-bridge
cd codex-bridge
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

macOS/Linux: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`

### 3. Đăng ký với Claude

Thay `<thư mục dự án>` bằng thư mục chứa các dự án bạn muốn Codex làm việc, ví dụ `D:\Projects` (nhiều thư mục thì cách nhau bằng `;` trên Windows, `:` trên macOS/Linux).

**Claude Code**: chạy ngay trong thư mục `codex-bridge`:

```powershell
# Windows (PowerShell)
claude mcp add codex-bridge --scope user -e CODEX_ALLOWED_ROOTS="<thư mục dự án>" -- "$PWD\.venv\Scripts\python.exe" "$PWD\server.py"
```
```bash
# macOS/Linux
claude mcp add codex-bridge --scope user -e CODEX_ALLOWED_ROOTS="<thư mục dự án>" -- "$PWD/.venv/bin/python" "$PWD/server.py"
```

Kiểm tra bằng `claude mcp list`: phải thấy `codex-bridge` ở trạng thái connected. Dời thư mục repo đi chỗ khác thì phải đăng ký lại.

**Claude Desktop**: mở `%APPDATA%\Claude\claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`), thêm đoạn dưới (thay `<repo>` bằng đường dẫn đầy đủ tới `codex-bridge`; trong JSON, dấu `\` viết thành `\\`), rồi khởi động lại Claude Desktop:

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

### 4. (Tuỳ chọn) Để Claude luôn làm theo quy trình

Chép nội dung [`CLAUDE.md.example`](CLAUDE.md.example) vào `CLAUDE.md` của **dự án bạn đang làm** (không phải repo này). Khi đó Claude tự lập plan và giao cho Codex mà bạn không cần nhắc.

### Cập nhật phiên bản mới

```powershell
cd codex-bridge
git pull
.venv\Scripts\pip install -r requirements.txt
```

Sau đó **khởi động lại Claude Code / Claude Desktop**: server đang chạy vẫn dùng code cũ cho tới khi được mở lại.

---

## Dùng thử

Mở Claude Code trong thư mục dự án và nói, ví dụ:

> Thêm chức năng xuất báo cáo tồn kho ra CSV. Bạn lập kế hoạch rồi giao cho Codex làm qua codex-bridge, review xong thì báo mình.

Hoặc gõ `/` rồi chọn prompt có sẵn **`plan_for_codex`**.

Claude sẽ đọc code, viết plan, gọi Codex, xem diff, nhờ Codex sửa nếu cần, rồi tóm tắt cho bạn. Mọi plan và báo cáo được lưu trong `<dự án>/.codex-bridge/` (thư mục này tự gitignore).

> **Nên dùng git** trong dự án: diff là cách Claude kiểm tra việc Codex làm, và bạn hoàn tác dễ dàng bằng `git checkout .` nếu không ưng.

---

## Chọn cách giao việc

| Tình huống | Cách | Nói với Claude, ví dụ |
|---|---|---|
| Việc nhỏ/vừa, muốn Claude kiểm soát từng bước | **Một Codex**: `codex_run_plan` | "giao cho Codex làm" |
| Có lệnh kiểm tra rõ ràng (test, build), muốn tự lặp tới khi đạt | **Nhóm chia vai**: `codex_run_team` | "dùng team Codex, kiểm tra bằng `pytest -q`" |
| Nhiều việc độc lập, không sửa chung file | **Song song**: `codex_run_parallel` | "chạy song song 3 việc này" |

### 1. Một Codex: `codex_run_plan`

1. Claude viết plan (mục tiêu, bối cảnh, các bước, tiêu chí xong, lệnh kiểm tra) và gọi `codex_run_plan`.
2. Codex làm xong, trả về báo cáo ngắn, `session_id` và danh sách file đã đổi.
3. Claude xem diff bằng `codex_review_changes`.
4. Có chỗ sai hoặc Codex hỏi lại → Claude gọi `codex_followup` với `session_id`: Codex sửa tiếp **trong cùng phiên**, nhớ những gì đã làm.

Việc cần nhìn (giao diện, hình vẽ, video): truyền `images`, tối đa 4 ảnh nằm trong dự án, ví dụ mẫu thiết kế hoặc ảnh chụp chỗ hiển thị sai (nói "gửi kèm ảnh `out/loi.png` cho Codex xem"). Dùng được cho cả `codex_run_plan` và `codex_followup`.

Muốn Codex chỉ phân tích, không sửa file: `sandbox="read-only"` (nói "chỉ cho Codex đọc, đừng sửa").

### 2. Nhóm chia vai: `codex_run_team`

```
implementer làm theo plan ─► tester viết test ─► server chạy verify_cmd
        ▲                                               │
        │                          fail ◄───────────────┤ pass
        │                            │                  ▼
        │                            │        reviewer đọc diff (chỉ đọc)
        │                            │                  │ CHANGES_REQUESTED
        └── implementer sửa trong cùng phiên ◄──────────┘          APPROVE ─► xong
```

- **implementer** (được sửa file): làm theo plan.
- **tester** (được sửa file): chỉ được viết file test, theo cách đặt tên của dự án (`test_*.py`, `*.test.ts`, `FooTest.java`, `FooTests.cs`, thư mục `tests/` hay `*.Tests/`...), tối đa 10 test. Tester làm theo mục tiêu và plan, **không được xem báo cáo của implementer**, để test kiểm tra yêu cầu chứ không chép lại những gì code đang làm. Đụng vào file nguồn là dừng với `tester_touched_source`.
- **reviewer** (chỉ đọc): đọc diff, kết thúc bằng `VERDICT: APPROVE` hoặc `VERDICT: CHANGES_REQUESTED`. **Chỉ chạy khi kiểm tra đã đạt**: test còn fail thì implementer sửa theo lỗi test luôn, không tốn lượt review. Diff gửi reviewer gồm cả nội dung file mới; dài quá 20.000 ký tự thì các file không đủ chỗ được liệt kê để reviewer tự mở, và trả về ở `review.diff_omitted` để Claude xem lại. File bạn đang sửa dở từ trước khi giao việc được báo riêng, để reviewer không bắt Codex bỏ chúng đi. Mỗi lỗi có mức `[blocking]` (sai chức năng, thiếu yêu cầu, lỗ hổng bảo mật...) hoặc `[minor]` (góp ý nhỏ): **chỉ lỗi `blocking` mới bắt làm thêm vòng**, số lỗi nhỏ có ở `review.minor_issues` để Claude tự quyết. Chỉ kết luận đúng `APPROVE` mới tính là duyệt. Reviewer Codex trả JSON theo schema cố định (`--output-schema`), bridge đổi lại thành dạng trên; Codex bản cũ không hỗ trợ và reviewer Gemini thì vẫn trả văn bản.
- **`verify_cmd`** là một lệnh bất kỳ, exit code 0 là đạt: `pytest -q`, `npm test`, `python scripts/check.py`... Server tự chạy (không qua shell, không tốn lượt Codex) và trả 60 dòng cuối; log đầy đủ ở `.codex-bridge/*-verify-*.log`. Không dùng được `&&`, `|`: cần nhiều bước thì viết một script.
- **`quick_verify_cmd`** (tuỳ chọn): lệnh nhanh dùng mỗi vòng (ví dụ chỉ test liên quan); đạt rồi mới chạy `verify_cmd` đầy đủ một lần ở cuối.

**Giới hạn để không chạy mãi:** tối đa `max_rounds` = 3 vòng, `max_codex_calls` = 8 lượt (tính cả lượt Gemini), 1 giờ cho cả lần chạy. Tự dừng sớm nếu implementer không thay đổi gì hoặc lỗi lặp lại y hệt. Lý do dừng nằm ở `status`:

| `status` | Nghĩa |
|---|---|
| `passed` | Kiểm tra đạt và reviewer đồng ý |
| `max_rounds_reached` | Hết số vòng mà chưa đạt |
| `stuck_no_changes` / `stuck_same_failure` | Implementer không đổi gì / lỗi y hệt vòng trước |
| `tester_touched_source` | Tester sửa file nguồn (không tự hoàn tác; xem `tester_source_files`) |
| `verify_timeout` / `final_verify_failed` | Lệnh kiểm tra quá giờ / lệnh đầy đủ ở cuối không đạt |
| `codex_budget_exhausted` / `time_budget_exhausted` | Hết lượt / hết giờ |
| `outside_allowed_paths` | Một vai sửa file ngoài `allowed_paths` (xem `outside_files`; không tự hoàn tác) |
| `error` | Lỗi bất ngờ giữa chừng (xem `error`); báo cáo các bước đã chạy vẫn còn trong `steps` |
| `implementer_failed`, `tester_failed`, `reviewer_failed`, `no_session_id` | Codex lỗi hoặc không lấy được phiên |

**Quay lại khi Codex sửa hỏng:** bridge chụp thư mục trước khi Codex chạy (`checkpoint_start`) và ở đầu mỗi vòng (`rounds[i].checkpoint`). Bạn chỉ cần nói "quay lại vòng 1": Claude gọi `codex_restore_checkpoint` để xem trước file nào sẽ đổi, hỏi bạn, rồi mới làm thật (`apply=true`).

- Quay lại nghĩa là mọi file trong `working_dir` về đúng từng byte như lúc chụp: chỗ sửa sau đó bị thay (kể cả chỗ bạn tự sửa), file tạo sau đó bị xoá. Bridge chụp hiện trạng trước, nên hoàn tác được bằng mốc `undo` trong kết quả.
- Không đụng tới nhánh, commit, phần bạn đã `git add` và file bị gitignore. Mốc nằm ở `refs/codex-bridge/`: `git push` thường không đẩy lên, nhưng `git log --all` có hiện.
- Giữ mốc của 5 lần chạy gần nhất. Không chụp khi `working_dir` (không tính file bị gitignore) quá 200 MB (kết quả có `checkpoint_error`). `codex_run_parallel` không chụp, vì mỗi việc đã có nhánh riêng.
- Xoá hết mốc: `git for-each-ref --format="delete %(refname)" refs/codex-bridge/ | git update-ref --stdin`.

**Cho agent xem hình rồi tự sửa** (tuỳ chọn, cho giao diện, hình vẽ, video): lệnh kiểm tra chỉ biết chạy được hay không, không biết đẹp hay xấu. Truyền `preview_images` là ảnh mà lệnh kiểm tra tạo ra mỗi lần chạy, ví dụ ảnh ghép các khung hình:

```json
"verify_cmd": "node render.mjs", "preview_images": ["out/sheet.png"], "visual_rounds": 1
```

- Khi kiểm tra đã đạt (và reviewer đã duyệt), implementer xem ảnh, sửa những chỗ xấu nhất, rồi mọi thứ được kiểm tra lại. Dùng được cho cả Codex và Gemini.
- Mỗi vòng xem hình tốn thêm một lượt agent; `visual_rounds` mặc định 1, tối đa 3, không trừ vào `max_rounds`. Agent thấy không cần sửa thì dừng luôn.
- Ảnh phải nằm trong `working_dir` và được lệnh kiểm tra tạo mới (nên để trong thư mục đã gitignore). Thiếu ảnh hay ảnh cũ thì bỏ qua bước này, lý do ở `look.skipped`; kết quả vẫn là `passed`.
- Lượt xem hình bị lỗi (mất mạng, hết hạn mức...) mà chưa đổi file nào thì cũng vậy. Đã sửa dở thì `status` báo lỗi và có `look.failed`, vì bản đó chưa được kiểm tra lại; muốn về bản đã đạt thì dùng mốc của vòng đó.
- Không truyền `preview_images` thì nhóm chạy y như trước. `codex_run_parallel` chưa có bước này.

Tiết kiệm lượt: tắt `write_tests` (không viết test) hoặc `review` (không review). Dù `status` là `passed`, Claude vẫn nên tự xem diff trước khi báo bạn.

### 3. Song song: `codex_run_parallel`

```
ban-hang/                       main (không bị đụng vào)
ban-hang.codex-wt/dang-nhap/   nhánh codex/dang-nhap  ◄── Codex 1 ┐ cùng lúc
ban-hang.codex-wt/xuat-csv/    nhánh codex/xuat-csv   ◄── Codex 2 ┘ (mặc định 2)
```

- Mỗi việc chạy trong một **git worktree** riêng, đặt cạnh repo, trên nhánh `codex/<tên>`. Tối đa 6 việc mỗi lần gọi.
- Worktree tạo từ commit cuối (HEAD): thay đổi chưa commit ở thư mục chính **không** có trong đó (server sẽ cảnh báo). Repo phải có ít nhất một commit.
- Việc có `verify_cmd` thì chạy bằng nhóm vai như trên; không có thì một implementer (Codex, hoặc Gemini nếu bạn chọn `engine: "agy"` cho implementer).
- Kết quả mỗi việc được commit lên nhánh riêng (`chore(codex): <tên>`). `overlapping_files` báo file bị nhiều việc cùng sửa (dễ xung đột khi merge).
- `working_dir` là thư mục con (ví dụ `backend/` trong monorepo) thì Codex và `verify_cmd` chạy trong đúng thư mục con đó của worktree, và chỉ thay đổi trong đó được commit. Vì worktree là bản sao cả repo, `CODEX_ALLOWED_ROOTS` phải chứa **gốc repo**, không chỉ thư mục con.
- **Server không bao giờ merge.** Quy trình sau đó: Claude review từng nhánh bằng `codex_review_branch` → hỏi bạn → bạn (hoặc Claude, khi được phép) merge → `codex_worktree_cleanup` gỡ worktree (nhánh vẫn giữ; xoá bằng `git branch -d codex/<tên>` khi không cần).
- Song song **nhanh hơn nhưng không rẻ hơn**: các Codex dùng chung hạn mức tài khoản.

---

## Tuỳ chỉnh: model, mức suy luận, Gemini

**Mặc định không cần chỉnh gì**: bridge không truyền model hay mức suy luận, Codex dùng cấu hình của nó (thường là model mới nhất, effort `medium`).

Muốn khác thì nói với Claude, ví dụ "dùng effort high" hoặc "dùng model gpt-…". Thứ tự ưu tiên:

> cài riêng của vai (`role_settings`) > tham số của lần gọi > biến môi trường (`CODEX_MODEL`, `CODEX_REASONING_EFFORT`) > mặc định của Codex

**Riêng từng vai** (`codex_run_team`, `codex_run_parallel`): ví dụ reviewer nhẹ, implementer mạnh:

```json
"role_settings": {"reviewer": {"reasoning_effort": "low"}, "implementer": {"reasoning_effort": "high"}}
```

Khi Codex làm sai nhiều lần, tăng effort trong `codex_followup` thường giúp được.

### Gemini (tuỳ chọn): reviewer hoặc implementer

#### Gemini làm reviewer

Một model khác thường bắt được lỗi khác. Nếu máy có [Antigravity CLI](https://antigravity.google) (`agy`, đã đăng nhập), nói với Claude "cho Gemini review", tương đương:

```json
"role_settings": {"reviewer": {"engine": "agy", "model": "gemini-4-carbon-medium"}}
```

- Bridge **không bao giờ tự chọn** Gemini: chỉ khi bạn yêu cầu (hoặc `CLAUDE.md` của dự án dặn).
- Reviewer bằng agy luôn chạy chỉ đọc (`--mode=plan --sandbox`). Vai tester không dùng được agy (tester cần chạy test).
- Không lấy `model`/`reasoning_effort` chung của Codex; xem tên model bằng `agy models`, hoặc đặt mặc định qua `AGY_MODEL`.
- agy lỗi hoặc hết hạn mức thì lượt đó tự chuyển sang Codex (bước đó có ghi `fallback`).

#### Gemini làm implementer, ví dụ dựng giao diện

Nói với Claude "cho Gemini làm giao diện", tương đương:

```json
"role_settings": {"implementer": {"engine": "agy"}}
```

- Cũng **chỉ khi bạn yêu cầu**; Claude không tự chọn.
- agy chạy `--mode=accept-edits --sandbox`: tự sửa file trong dự án nhưng **không chạy được lệnh** (build, test, dev server). Server vẫn chạy `verify_cmd`, tester và reviewer vẫn là Codex (trừ khi bạn cũng chọn Gemini cho reviewer).
- Ghi file **ngoài** dự án bị agy chặn: lượt đó dừng, báo lỗi `cần quyền "write_file"`, rồi chuyển sang Codex.
- **agy không xoá, không đổi tên được file** (không có shell, không có công cụ xoá). agy được dặn trước nên không thử, mà ghi file cần xoá vào mục câu hỏi của báo cáo; Claude đọc rồi tự xoá (hoặc giao Codex), bạn vẫn thấy trong diff.
- Vòng sửa nối tiếp phiên agy (`--conversation`). agy lỗi thì implementer chuyển hẳn sang Codex, mở phiên mới với đủ goal và plan.
- File agy sửa hiện trên plan view với nhãn `(agy)`. Trong `steps`, bước của agy có `"engine": "agy"`.
- Viết plan rõ ai tạo file gì và test viết bằng gì. Ví dụ "chỉ sửa index.html; tester viết `test_*.py` bằng unittest, kiểm tra bằng `python check_ui.py`". Ghi "không tạo file khác" khiến tester không dám viết test; không nói dạng test thì tester có thể viết test chạy trong trình duyệt mà `verify_cmd` không chạy được.

Đã kiểm tra thật với agy 1.6.1 và Codex CLI 0.179.0 trên repo nháp (dựng trang to-do bằng HTML/JS).

---

## Kết quả và log

Mọi thứ tool trả về đều đi vào ngữ cảnh của Claude, nên bridge giữ output gọn:

- **Báo cáo của Codex** ngắn theo mẫu (Done / Files changed / Verification / Problems), tối đa 2.000 ký tự: dài hơn thì bỏ khúc giữa, giữ phần đầu và phần cuối (nơi có câu hỏi và dòng `VERDICT`).
- **Diff** quá 12.000 ký tự thì chỉ trả `diff_stat` (file nào đổi bao nhiêu dòng); Claude xem tiếp từng file bằng `paths`.
- **Danh sách file** dài quá 100 thì bị cắt, kèm tổng số ở `<tên>_total` (ví dụ `changed_files_total`). Git lỗi hoặc quá giờ thì có `git_error`, không bị hiểu nhầm là "không có thay đổi".
- **`codex_run_team`**: chỉ bước cuối và lần review cuối có `report` đầy đủ; các bước khác chỉ có `brief` (mục câu hỏi/lỗi của báo cáo). **`codex_run_parallel`**: mỗi việc trả `brief`.
- **Số token Codex đã dùng** (khi Codex CLI có báo): `usage` của cả lần chạy và từng bước ở `codex_run_team`, của từng việc và tổng ở `codex_run_parallel`; `codex_run_plan` / `codex_followup` trả `session_usage`, là số **cộng dồn của cả phiên**. `cached_input_tokens` là phần nằm trong `input_tokens` được dùng lại từ cache. Trang plan view hiện tổng của mỗi lần chạy và số của từng vai / từng việc khi chúng chạy xong (trừ `codex_followup`). Lượt Gemini không có số.
- **Bản đầy đủ** luôn nằm trong `<dự án>/.codex-bridge/` (đường dẫn ở `report_log`, `plan_log`, `log`). Xem lại bằng `codex_history`. Log cũ được nén theo tháng vào `archive-YYYYMM.zip`.
- **Diff và tiến độ chi tiết** không trả về cho Claude mà ghi ra trang [plan view](#xem-tiến-độ-bằng-hình-plan-view); tool chỉ thêm đường dẫn `plan_view`.

---

## Xem tiến độ bằng hình (plan view)

Một trang HTML trên máy cho bạn tự xem Claude định sửa gì, Claude và Codex đã sửa gì, để làm gì, và Codex đang chạy tới đâu, mà không phải hỏi Claude. Không tốn token: dữ liệu ghi ra file, không đi qua ngữ cảnh của Claude.

### Mở trang

- Dự án bất kỳ, sau lần đầu Codex chạy qua bridge (hoặc sau khi Claude viết kế hoạch, nếu đã bật hook): `<dự án>/.codex-bridge/plan-view.html` (đường dẫn có trong `plan_view` của kết quả tool).
- Trong repo này: `docs/plan-view.html`.

Trang tự làm mới mỗi 5 giây (tắt bằng ô **Tự làm mới**). Mở trực tiếp bằng trình duyệt, không cần server.

### Trang có gì

| Mục | Nội dung |
|---|---|
| **Đang làm** | Việc đang giao: tên việc, vai nào đang chạy và chạy bao lâu, 5 thao tác mới nhất của Codex (lệnh đang chạy, file vừa sửa, lời nhắn; cập nhật mỗi vài giây) và plan đã giao. Không có việc nào chạy thì hiện lần giao gần nhất. agy không báo từng thao tác |
| **Các bước** | Kế hoạch Claude viết: danh sách dọc (chưa làm / đang làm / xong), thanh tiến độ ở đầu trang chia theo bước. Bấm một bước để lọc cây thư mục theo file của bước đó (bấm lại để bỏ lọc); nút **Xem … file đã sửa** nhảy tới diff của bước |
| **Tiến độ Codex** | Mọi tool giao việc cho Codex đều hiện ở đây ngay khi bắt đầu (trang có sẵn từ giây đầu). `codex_run_plan` / `codex_followup`: một chip Codex (đang chạy → xong / thất bại), bấm xem báo cáo. Tool lỗi giữa chừng thì lần chạy hiện "lỗi" kèm thông báo. Với `codex_run_team`: mỗi vòng một hàng `implementer → test → reviewer`, chip vàng là đang chạy, xanh đạt, đỏ không đạt; bấm chip xem báo cáo, output test, nhận xét và `VERDICT` của reviewer. Với `codex_run_parallel`: mỗi việc một chip (đang chờ / đang chạy / xong) |
| **Chỗ đã sửa** | Xếp theo bước, tên bước là mục đích. Mỗi file một dòng `+thêm −bớt`, nhãn `Claude` hoặc `Codex · <vai/việc>` (kèm "Codex ghi: …" lấy từ báo cáo); bấm để mở diff so với HEAD. Bước đã xong tự thu gọn |
| **Cây thư mục** | Nằm cạnh các bước, vẽ theo cây thật của dự án (lấy từ `git ls-files`, mọi ngôn ngữ). Thư mục có file trong kế hoạch hoặc đã sửa thì mở sẵn, tô màu theo trạng thái (sẽ sửa / đang sửa / xong / bị ảnh hưởng); mỗi file ghi thuộc bước nào và `+thêm −bớt` nếu đã sửa thật, bấm vào để mở diff. Thư mục không đụng tới hiện mờ, nhiều quá thì gom một dòng. Chỉ lưu tên thư mục và số file, không lưu tên các file khác |
| **Vừa sửa** | 30 lần sửa gần nhất |

### Ai ghi dữ liệu

Tất cả nằm trong `<dự án>/.codex-bridge/plan.js` (thư mục đã tự gitignore):

- **Kế hoạch**: Claude viết trước mỗi việc nhiều bước, đổi trạng thái bước khi bắt đầu/xong (xem `CLAUDE.md.example` để Claude làm theo).
- **Chỗ Codex sửa và tiến độ**: server tự ghi. Chỉ tính file đổi trong chính lần chạy đó (so hash trước/sau), nên chỗ Claude sửa trước không bị nhận nhầm.
- **Chỗ Claude sửa**: hook `scripts/plan_touch.py` (bật ở dưới). Chỉ ghi khi đã có `plan.js`. Khi Claude vừa viết `plan.js` bằng Edit/Write, hook thêm luôn cây thư mục và chép bản mới nhất của trang vào `.codex-bridge/`.

### Bật hook cho chỗ Claude sửa (tuỳ chọn)

Thêm vào `.claude/settings.local.json` của dự án (đổi đường dẫn tới repo codex-bridge của bạn), rồi mở `/hooks` hoặc khởi động lại Claude Code:

```json
{
  "hooks": {
    "PostToolUse": [{
      "matcher": "Edit|Write|MultiEdit|NotebookEdit",
      "hooks": [{
        "type": "command",
        "command": "python \"D:/path/to/codex-bridge/scripts/plan_touch.py\" 2>/dev/null || true",
        "timeout": 10
      }]
    }]
  }
}
```

Hook không bao giờ làm gián đoạn Claude (lỗi bị bỏ qua). File bị gitignore chỉ được ghi tên, không chép nội dung.

### Giữ trang gọn

- Diff mỗi file tối đa 8.000 ký tự; `plan.js` quá 1 MB thì bỏ diff của lần sửa cũ nhất (giữ tên file, số dòng).
- Kế hoạch không còn bước đang làm và cũ hơn commit mới nhất được chuyển sang `<ngày giờ>-plan.js` (mở lại bằng nút "Mở kế hoạch khác…", nén theo tháng cùng log).
- Giữ 10 lần chạy Codex gần nhất.

### Giới hạn hiện tại

- Hook chỉ thấy sửa bằng công cụ Edit/Write của Claude, không thấy sửa bằng lệnh shell.
- File được gắn vào bước đang "đang làm". Nếu đã có commit sau lần đầu bước đó nhận chỗ sửa (bước bị bỏ quên), chỗ sửa mới vào "Ngoài kế hoạch" với nhãn **bước cũ chưa cập nhật**; file không có trong `files` của bước có nhãn **ngoài file của bước**. Commit giữa chừng một bước cũng khiến bước đó bị coi là cũ.
- Diff tính so với HEAD, nên một file sửa ở hai bước thì bước sau hiện cả thay đổi của bước trước.
- "Codex ghi: …" là lời Codex tự khai; diff mới là bằng chứng.

---

## Danh sách tool

| Tool | Việc làm |
|---|---|
| `codex_run_plan(plan, working_dir, sandbox, model, reasoning_effort, timeout_sec, allowed_paths, images)` | Giao một plan cho Codex, chờ xong, trả báo cáo + `session_id` + file đã đổi |
| `codex_followup(session_id, message, working_dir, ...)` | Nhắn tiếp trong cùng phiên Codex (sửa lỗi, trả lời câu hỏi) |
| `codex_review_changes(working_dir, paths, max_chars)` | `git diff` so với HEAD (cả thay đổi đã stage) + file mới chưa track, chỉ trong `working_dir` (đường dẫn tính theo thư mục đó) |
| `codex_history(working_dir, limit)` | Liệt kê plan/báo cáo gần đây trong `.codex-bridge/` |
| `codex_run_team(goal, plan, working_dir, verify_cmd, ...)` | Nhóm implementer / tester / reviewer tự lặp tới khi đạt |
| `codex_restore_checkpoint(working_dir, checkpoint_ref, apply)` | Xem trước, rồi đưa file về một mốc của `codex_run_team` (chụp hiện trạng trước để hoàn tác được) |
| `codex_run_parallel(tasks, working_dir, max_parallel, commit, ...)` | Nhiều việc độc lập cùng lúc, mỗi việc một worktree + nhánh `codex/<tên>` |
| `codex_review_branch(working_dir, branch, paths, max_chars)` | Diff của một nhánh so với điểm tách khỏi HEAD, như xem một PR |
| `codex_worktree_cleanup(working_dir, names, force)` | Gỡ worktree `codex/*` trong `<repo>.codex-wt` (giữ nhánh; worktree bạn tự tạo ở chỗ khác không bị đụng; worktree còn thay đổi chưa commit thì bỏ qua trừ khi `force`) |
| Prompt `plan_for_codex(task, working_dir)` | Quy trình mẫu: đọc code → plan → giao → review → sửa → tóm tắt |

---

## Biến môi trường

Tất cả đều tuỳ chọn. Đặt bằng `-e TÊN=giá_trị` khi `claude mcp add`, hoặc trong mục `env` của Claude Desktop.

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `CODEX_ALLOWED_ROOTS` | (trống = mọi thư mục) | Chỉ cho làm việc trong các thư mục này. **Nên đặt** |
| `CODEX_BIN` | tìm trong PATH | Đường dẫn tới codex, ví dụ `C:\Users\<tên>\AppData\Roaming\npm\codex.cmd` |
| `CODEX_MODEL` | (theo Codex) | Model mặc định cho Codex |
| `CODEX_REASONING_EFFORT` | (theo Codex) | Mức suy luận mặc định: `low`, `medium`, `high`... |
| `CODEX_TIMEOUT_SEC` | 1800 | Thời gian tối đa mỗi lần chạy Codex |
| `CODEX_VERIFY_TIMEOUT_SEC` | 300 | Thời gian tối đa mỗi lần chạy lệnh kiểm tra |
| `CODEX_VERIFY_ALLOW` | `pytest,python,python3,py,npm,npx,node,pnpm,yarn,ffprobe,make,cargo,go,dotnet,mvn,gradle` | Chương trình được dùng làm lệnh kiểm tra (cách nhau bằng dấu phẩy) |
| `CODEX_TEAM_MAX_SEC` | 3600 | Ngân sách thời gian cho cả một lần chạy nhóm |
| `CODEX_MAX_PARALLEL` | 2 | Số Codex chạy cùng lúc trong `codex_run_parallel` |
| `CODEX_LOG_KEEP` | 50 | Số log mới nhất giữ nguyên; cũ hơn được nén |
| `CODEX_LOG_MAX_MB` | 50 | Tổng dung lượng file nén; vượt thì xoá file nén cũ nhất (luôn giữ file mới nhất) |
| `AGY_BIN` / `AGY_MODEL` | tìm trong PATH / (theo agy) | Lệnh `agy` và model mặc định khi một vai chạy bằng Gemini |

**Hết giờ hoặc bạn bấm Esc** thì Codex bị dừng hẳn, kể cả tiến trình con (`codex.cmd` → `node`). Phần đã làm vẫn còn; nếu có `session_id` thì nhờ Claude `codex_followup` để làm tiếp.

---

## An toàn

- **Sandbox**: Codex chỉ chạy `workspace-write` (sửa được trong thư mục dự án) hoặc `read-only`. Bridge **không** cho dùng `danger-full-access`. Codex được dặn không commit/push.
- **Hạn mức**: mỗi lượt Codex (và Gemini) tốn hạn mức tài khoản của bạn.
- **Lệnh kiểm tra chạy ngoài sandbox, với quyền của bạn**, trên code Codex vừa viết (test, `conftest.py`, script...). `CODEX_VERIFY_ALLOW` chỉ để tránh gọi nhầm chương trình, không phải rào bảo mật: `python`, `node`, `npx` vốn chạy được code bất kỳ. Chỉ dùng `codex_run_team` / `codex_run_parallel` có `verify_cmd` trên dự án bạn sẵn sàng chạy test.
- Bridge coi Codex, Gemini và nội dung chúng trả về là **không tin cậy**:
  - `session_id`, tên model, tên nhánh bắt đầu bằng `-` bị từ chối, nên không thể biến thành cờ của CLI (ví dụ cờ tắt sandbox).
  - Mọi lệnh git của bridge (kể cả commit lên nhánh `codex/*`, `git diff`, tạo worktree) **không chạy git hook** (husky/pre-commit...), vì Codex sửa được hook nằm trong repo.
  - `.codex-bridge/` là symlink/junction thì bridge từ chối ghi log; file log là symlink thì bị bỏ qua.
  - Output của tiến trình con giữ tối đa 16 MB mỗi luồng; `timeout_sec`, `max_chars`, `limit`, `max_parallel` bị kẹp trong khoảng hợp lý.
- **Khoá bí mật được che thành `[REDACTED]`** trước khi ghi log, ghi trang plan view và trả báo cáo / output kiểm tra / lỗi về cho Claude: key OpenAI, Anthropic, GitHub, Google, AWS, Slack, JWT, private key, mật khẩu trong URL, và giá trị của các tên như `API_KEY`, `SECRET`, `TOKEN`, `PASSWORD`. Cần biết:
  - Chỉ nhận ra các dạng phổ biến, nên vẫn phải để khoá trong `.env` (đã gitignore), không để trong code hay plan.
  - **Không che** plan gửi cho Codex, và diff của `codex_review_changes` / `codex_review_branch` / reviewer: người review phải thấy đúng code để phát hiện khoá bị lộ.
  - Log ghi bởi bản cũ không được sửa lại trên đĩa.
- **Đặt `CODEX_ALLOWED_ROOTS`**: để trống thì bridge nhận mọi thư mục.
- **Giới hạn chỗ được sửa bằng `allowed_paths`**: ví dụ `["src/pay", "README.md"]` (theo `working_dir`, không dùng `*`). Codex được dặn trước, rồi bridge so file trước và sau: sửa ra ngoài thì trả `outside_files`, còn `codex_run_team` và từng việc của `codex_run_parallel` dừng với status `outside_allowed_paths`. Bridge **không tự hoàn tác** và không thấy file bị gitignore. Cần git.

---

## Xử lý sự cố

| Hiện tượng | Cách xử lý |
|---|---|
| `claude mcp list` không thấy `codex-bridge` hoặc báo failed | Đăng ký lại ở bước 3 bằng **đường dẫn đầy đủ** tới `python.exe` trong `.venv` và `server.py`; thử chạy `.venv\Scripts\python server.py` xem có lỗi import không |
| Báo không chạy được `codex` | Đặt `CODEX_BIN` trỏ tới `codex.cmd` (xem `where codex`) |
| "… nằm ngoài CODEX_ALLOWED_ROOTS" | Thêm thư mục dự án vào `CODEX_ALLOWED_ROOTS` rồi đăng ký lại server |
| "… không nằm trong CODEX_VERIFY_ALLOW" | Dùng chương trình có trong danh sách, hoặc thêm vào `CODEX_VERIFY_ALLOW` |
| "… có ký tự đặc biệt của cmd.exe" | Trên Windows, `npm`/`npx`/`yarn` chạy qua cmd.exe nên `verify_cmd` không được chứa `& \| < > ^ % "`. Đưa lệnh vào script trong `package.json` |
| Kết quả có `warning` "Không đọc được session_id" | Codex CLI có thể đã đổi định dạng output; `codex_followup` không dùng được cho lần đó, giao lại bằng `codex_run_plan` và báo lỗi cho repo |
| `timed_out: true` | Việc quá dài: chia plan nhỏ hơn, hoặc tăng `timeout_sec` / `CODEX_TIMEOUT_SEC`; nếu có `session_id` thì followup để làm tiếp |
| Gemini không trả lời, bước reviewer hoặc implementer có `fallback` | agy chưa cài, chưa đăng nhập hoặc hết hạn mức; lượt đó đã tự dùng Codex. Kiểm tra bằng `agy --version` |
| "Repo chưa có commit nào" khi chạy song song | Commit một lần trước khi dùng `codex_run_parallel` |
| "Đã có thư mục …" / "Nhánh codex/… đã tồn tại" | Gọi `codex_worktree_cleanup`, merge/xoá nhánh cũ, hoặc đổi tên việc |
| "… là symlink hoặc trỏ ra ngoài dự án" | Xoá `<dự án>/.codex-bridge` (là symlink/junction) rồi chạy lại |
| Vừa cập nhật mà hành vi vẫn như cũ | Khởi động lại Claude Code / Claude Desktop |
| Console in lỗi `cp1252` với tiếng Việt | Lỗi hiển thị của console, không phải của code: đặt `PYTHONIOENCODING=utf-8` |

---

## Phát triển

```
server.py                 điểm chạy: tạo server rồi mcp.run() qua stdio
codex_bridge/
  config.py               biến môi trường (CODEX_*, AGY_*), PLAN_HEADER, các giới hạn
  process.py              chạy tiến trình con: stdin, timeout, dừng cả cây tiến trình, giới hạn output
  workspace.py            kiểm tra thư mục; ghi/đọc/nén log trong .codex-bridge/; clip, brief
  redact.py               che khoá bí mật trước khi ghi log / plan view / trả về
  git.py                  git status / diff (chỉ đọc), dấu vân tay thay đổi
  codex.py                gọi `codex exec`, đọc JSONL   ← phần duy nhất phụ thuộc Codex CLI
  agy.py                  gọi Antigravity CLI (Gemini): reviewer chỉ đọc, implementer sửa file
  roles.py                các vai: lời dặn + sandbox; cài đặt theo vai
  images.py               kiểm tra ảnh gửi kèm cho agent; lời dặn của vòng xem hình
  scope.py                giới hạn file được sửa cho từng việc (allowed_paths)
  verify.py               chạy lệnh kiểm tra (allowlist, không qua shell)
  team.py                 vòng lặp nhiều vai và các rào chắn
  worktree.py             tạo / commit / gỡ git worktree
  parallel.py             chạy nhiều việc cùng lúc, báo file trùng
  checkpoint.py           mốc mỗi vòng của codex_run_team: chụp và quay lại
  tools.py                9 tool MCP: chỉ ghép các phần trên
  prompts.py              prompt plan_for_codex
  app.py                  tạo FastMCP, đăng ký tool + prompt
tests/                    test bằng Codex/agy giả (không tốn hạn mức)
docs/luong-hoat-dong.html sơ đồ luồng hoạt động
```

**Chạy test** (miễn phí, không gọi Codex thật):

```powershell
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
```

**Mở rộng:**
- Thêm tool: một hàm `async` trong `tools.py` rồi thêm vào `ALL_TOOLS`. Chữ ký hàm thành schema, docstring thành mô tả Claude đọc, nên viết docstring cẩn thận.
- Thêm vai: một `Role` trong `roles.py`.
- Thêm agent khác: một module cạnh `codex.py`, trả về cùng dạng dict (`exit_code`, `session_id`, `codex_report`, `errors`, `stderr_tail`), như `agy.py`.

Quy ước: commit theo Conventional Commits (`fix(team): ...`); tài liệu, docstring, thông báo lỗi bằng tiếng Việt; lời dặn gửi cho Codex bằng tiếng Anh.

## Giấy phép

MIT. Xem [LICENSE](LICENSE).
