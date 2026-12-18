"""Gọi Codex CLI (`codex exec`) và đọc kết quả. Phần duy nhất phụ thuộc vào Codex."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from .config import CODEX_BIN, DEFAULT_MODEL
from .git import is_git_repo
from .process import run


def parse_jsonl(stdout: str) -> tuple[str | None, list[str]]:
    """Lấy session/thread id và danh sách lỗi từ output --json của codex exec."""
    session_id, errors = None, []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = ev.get("type", "")
        if etype in ("thread.started", "session.created") and not session_id:
            session_id = ev.get("thread_id") or ev.get("session_id")
        if etype in ("error", "turn.failed"):
            msg = ev.get("message") or (ev.get("error") or {}).get("message")
            if msg:
                errors.append(msg)
    return session_id, errors


async def codex_exec(
    prompt: str,
    cwd: Path,
    sandbox: str,
    model: str | None,
    timeout: int,
    resume_session: str | None = None,
) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        last_msg_file = Path(tmp) / "last_message.md"
        cmd = [CODEX_BIN, "exec", "--json", "-o", str(last_msg_file), "--sandbox", sandbox]
        if model or DEFAULT_MODEL:
            cmd += ["-m", model or DEFAULT_MODEL]
        if not await is_git_repo(cwd):
            cmd.append("--skip-git-repo-check")
        if resume_session:
            cmd += ["resume", resume_session]
        cmd.append("-")  # đọc prompt từ stdin -> tránh giới hạn độ dài / lỗi dấu ngoặc trên Windows

        code, stdout, stderr = await run(cmd, cwd, stdin_text=prompt, timeout=timeout)
        session_id, errors = parse_jsonl(stdout)
        final = last_msg_file.read_text(encoding="utf-8") if last_msg_file.exists() else ""

    result = {
        "exit_code": code,
        "session_id": session_id or resume_session,
        "codex_report": final or "(Codex không trả về báo cáo cuối)",
        "errors": errors,
        "stderr_tail": stderr[-2000:] if code != 0 else "",
    }
    if not result["session_id"]:
        result["warning"] = (
            "Không đọc được session_id từ output của Codex (có thể Codex đã đổi tên sự kiện JSONL), "
            "nên codex_followup sẽ không dùng được cho lần chạy này. Hãy giao lại việc bằng codex_run_plan."
        )
    return result
