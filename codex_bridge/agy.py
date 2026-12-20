"""Gọi Antigravity CLI (`agy`, model Gemini) ở chế độ CHỈ ĐỌC. Hiện chỉ dùng cho vai reviewer.

Đã kiểm tra với agy 1.5.25:
- `-p=` bật chế độ không giao diện; prompt đi qua stdin dạng stream-json
  `{"event":"user","message":{"content":"..."}}` (tránh giới hạn độ dài dòng lệnh Windows).
- `--mode=plan --sandbox`: agy không sửa file trong dự án; lệnh cần cấp quyền bị tự từ chối.
- Chế độ không giao diện không hỏi được quyền: agy định chạy lệnh (thường là chạy test) thì bị chặn
  và KẾT THÚC lượt mà không trả lời. Luật deny trong --settings không giúp được, nên dặn trước bằng NO_COMMANDS.
- Output là NDJSON; sự kiện cuối `{"event":"result","result":{status, response, conversation_id, error}}`.

Trả về cùng dạng dict với codex_exec để các tầng trên dùng chung.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .codex import check_model
from .config import AGY_BIN, AGY_MODEL
from .process import run, timed_out


# Gắn trước prompt gửi cho agy (tiếng Anh như mọi prompt gửi cho agent).
NO_COMMANDS = (
    "IMPORTANT: You cannot run shell commands or tests in this session (they are blocked and would end your turn "
    "with no answer). The planner already ran the verification shown below. Review only by reading the diff and, "
    "if needed, the files. Answer directly in the required format.\n\n"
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


async def agy_exec(prompt: str, cwd: Path, model: str | None, timeout: int, effort: str | None = None) -> dict:
    cmd = [
        AGY_BIN,
        "--input-format=stream-json",
        "--output-format=stream-json",
        "--mode=plan",  # chỉ đọc: không bao giờ dùng --dangerously-skip-permissions
        "--sandbox",
        *agy_args(model, effort),
        "-p=",
    ]
    stdin = json.dumps({"event": "user", "message": {"content": NO_COMMANDS + prompt}}, ensure_ascii=False) + "\n"
    try:
        code, stdout, stderr = await run(cmd, cwd, stdin_text=stdin, timeout=timeout)
    except OSError as e:  # chưa cài agy
        code, stdout, stderr = 127, "", f"Không chạy được agy ({AGY_BIN}): {e}"
    res = parse_result(stdout)
    ok = code == 0 and res.get("status") == "SUCCESS" and bool(res.get("response", "").strip())
    errors = [res["error"]] if res.get("error") else []
    if not ok and not errors:
        errors = [f"agy không trả lời (exit {code}, status={res.get('status')!r})"]
        if "auto-denied" in stderr or res.get("denied_actions"):
            errors.append("agy định chạy lệnh nên bị chặn và dừng lượt (chế độ chỉ đọc).")
    out = {
        "exit_code": 0 if ok else (code or 1),
        "session_id": res.get("conversation_id"),
        "codex_report": res.get("response") or "(agy không trả về câu trả lời)",
        "errors": errors,
        "stderr_tail": stderr[-2000:] if not ok else "",
        "engine": "agy",
    }
    if timed_out(code, stderr):
        out["timed_out"] = True
    return out
