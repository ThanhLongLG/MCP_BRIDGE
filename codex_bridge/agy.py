"""Gọi Antigravity CLI (`agy`, model Gemini). Dùng cho vai reviewer (chỉ đọc) và implementer (sửa file).

Đã kiểm tra với agy 1.5.25:
- `-p=` bật chế độ không giao diện; prompt đi qua stdin dạng stream-json
  `{"event":"user","message":{"content":"..."}}` (tránh giới hạn độ dài dòng lệnh Windows).
- `--mode=plan --sandbox`: agy không sửa file trong dự án; lệnh cần cấp quyền bị tự từ chối.

Đã kiểm tra với agy 1.6.1 (implementer):
- `--mode=accept-edits`: tự sửa file trong dự án, lệnh vẫn bị chặn. Ghi file NGOÀI dự án cần quyền
  `write_file` nên bị tự từ chối và lượt kết thúc không trả lời (stderr nêu tên quyền).
- `--conversation=<id>` nối đúng phiên (id dạng UUID). agy không xoá được file (không có shell).
- Chế độ không giao diện không hỏi được quyền: agy định chạy lệnh (thường là chạy test) thì bị chặn
  và KẾT THÚC lượt mà không trả lời. Luật deny trong --settings không giúp được, nên dặn trước bằng NO_COMMANDS.
- Output là NDJSON; sự kiện cuối `{"event":"result","result":{status, response, conversation_id, error}}`.

Trả về cùng dạng dict với codex_exec để các tầng trên dùng chung.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .codex import check_model, check_session_id
from .config import AGY_BIN, AGY_MODEL
from .process import run, timed_out
from .redact import redact


# Gắn trước prompt gửi cho agy (tiếng Anh như mọi prompt gửi cho agent).
NO_COMMANDS = (
    "IMPORTANT: You cannot run shell commands or tests in this session (they are blocked and would end your turn "
    "with no answer). The planner already ran the verification shown below. Review only by reading the diff and, "
    "if needed, the files. Answer directly in the required format.\n\n"
)
NO_COMMANDS_EDIT = (
    "IMPORTANT: You cannot run shell commands, tests, builds or dev servers in this session (they are blocked "
    "and would end your turn with no answer). Make the changes by editing files only, inside this project. "
    "You cannot delete, move or rename files: do not try. If a file should be deleted or renamed, leave it as it is "
    "and list it under \"## Problems / questions for the planner\" (the planner will do it). "
    "The planner runs the verification after you finish. Answer directly in the required format.\n\n"
)


IMAGES = (
    "\n\n## Images\nOpen each of these image files with your file viewing tool (not a shell command) and look at it "
    "before you answer:\n"
)


def agy_args(model: str | None, effort: str | None) -> list[str]:
    """Cờ model / mức suy luận cho agy. Không có gì thì agy dùng mặc định của nó."""
    args = []
    model = model or AGY_MODEL
    if model:
        args.append(f"--model={check_model(model)}")
    if effort:
        if not re.fullmatch(r"[a-z]+", effort):
            raise ValueError(f"reasoning_effort không hợp lệ: {effort!r} (agy nhận low|medium|high|xhigh|max)")
        args.append(f"--effort={effort}")
    return args


def parse_result(stdout: str) -> dict:
    """Lấy sự kiện `result` cuối cùng trong output NDJSON của agy."""
    result: dict = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("event") == "result" and isinstance(ev.get("result"), dict):
            result = ev["result"]
    return result


async def agy_exec(
    prompt: str,
    cwd: Path,
    model: str | None,
    timeout: int,
    effort: str | None = None,
    writes: bool = False,
    resume: str | None = None,
    images: list[str] | None = None,
) -> dict:
    """`writes`: cho sửa file (`accept-edits`), lệnh vẫn bị chặn. `resume`: conversation_id để nối phiên.
    `images`: ảnh trong dự án để agy tự mở xem, đường dẫn đã qua images.check."""
    cmd = [
        AGY_BIN,
        "--input-format=stream-json",
        "--output-format=stream-json",
        # Không bao giờ dùng --dangerously-skip-permissions: lệnh luôn phải bị chặn.
        "--mode=accept-edits" if writes else "--mode=plan",
        "--sandbox",
        *agy_args(model, effort),
        *([f"--conversation={check_session_id(resume)}"] if resume else []),
        "-p=",
    ]
    header = NO_COMMANDS_EDIT if writes else NO_COMMANDS
    if images:
        prompt += IMAGES + "".join(f"- {p}\n" for p in images)
    stdin = json.dumps({"event": "user", "message": {"content": header + prompt}}, ensure_ascii=False) + "\n"
    try:
        code, stdout, stderr = await run(cmd, cwd, stdin_text=stdin, timeout=timeout)
    except OSError as e:  # chưa cài agy
        code, stdout, stderr = 127, "", f"Không chạy được agy ({AGY_BIN}): {e}"
    res = parse_result(stdout)
    response = res.get("response")
    if not isinstance(response, str):  # null khi agy dừng mà không trả lời
        response = ""
    ok = code == 0 and res.get("status") == "SUCCESS" and bool(response.strip())
    errors = [res["error"]] if res.get("error") else []
    if not ok and not errors:
        errors = [f"agy không trả lời (exit {code}, status={res.get('status')!r})"]
        if "auto-denied" in stderr or res.get("denied_actions"):
            # Ví dụ stderr: 'a tool required the "write_file" permission ... auto-denied' (ghi file ngoài dự án).
            perm = re.search(r'required the "([\w-]+)" permission', stderr)
            errors.append(
                f'agy cần quyền "{perm.group(1)}" (ví dụ ghi file ngoài dự án) nên bị chặn và dừng lượt.' if perm
                else "agy định chạy lệnh nên bị chặn và dừng lượt (chế độ không giao diện không cho chạy lệnh)."
            )
    out = {
        "exit_code": 0 if ok else (code or 1),
        "session_id": res.get("conversation_id"),
        "codex_report": redact(response) or "(agy không trả về câu trả lời)",
        "errors": [redact(e) for e in errors],
        "stderr_tail": redact(stderr[-4000:])[-2000:] if not ok else "",
        "engine": "agy",
    }
    if timed_out(code, stderr):
        out["timed_out"] = True
    return out
