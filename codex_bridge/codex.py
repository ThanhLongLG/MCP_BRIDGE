"""Gọi Codex CLI (`codex exec`) và đọc kết quả. Phần duy nhất phụ thuộc vào Codex."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from .config import CODEX_BIN, DEFAULT_EFFORT, DEFAULT_MODEL
from .git import is_git_repo
from .process import on_progress, run, timed_out
from .redact import redact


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
            err = ev.get("error")  # thường là {"message": ...}, nhưng có thể là chuỗi
            msg = ev.get("message") or (err.get("message") if isinstance(err, dict) else err)
            if msg:
                errors.append(str(msg))
    return session_id, errors


USAGE_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens")


def parse_usage(stdout: str) -> dict[str, int] | None:
    """Số token trong sự kiện `turn.completed` cuối cùng; None nếu không có (lỗi, hết giờ, Codex đổi định dạng).

    Codex báo số CỘNG DỒN của cả phiên, kể cả các lượt trước khi `resume` (đã kiểm tra trên CLI 0.179.0).
    """
    usage = None
    for line in stdout.splitlines():
        if '"turn.completed"' not in line:
            continue
        try:
            ev = json.loads(line)
            if ev["type"] == "turn.completed":
                found = {k: ev["usage"][k] for k in USAGE_KEYS}
                usage = found if all(type(n) is int and n >= 0 for n in found.values()) else usage
        except (ValueError, KeyError, TypeError):
            continue
    return usage


def usage_since(now: dict[str, int], before: dict[str, int] | None) -> dict[str, int]:
    """Phần của riêng lượt này, từ hai số cộng dồn của cùng phiên. Số giảm nghĩa là không cộng dồn: giữ nguyên."""
    if not before or any(now[k] < before[k] for k in USAGE_KEYS):
        return now
    return {k: now[k] - before[k] for k in USAGE_KEYS}


def sum_usage(items) -> dict[str, int] | None:
    """Tổng của nhiều lượt, bỏ qua lượt không có số; None nếu không lượt nào có."""
    found = [u for u in items if u]
    return {k: sum(u[k] for u in found) for k in USAGE_KEYS} if found else None


# Codex bọc lệnh trong shell: '"C:\\...\\powershell.exe" -Command 'python -m unittest'', "/bin/bash -lc '...'".
_SHELL_WRAP = re.compile(r'^"?[^"\s]*?(?:powershell|pwsh|bash|zsh|sh|cmd)(?:\.exe)?"?\s+(?:[-/][A-Za-z]+\s+)+(.*)$', re.S | re.I)
_KIND = {"add": "tạo", "delete": "xoá", "update": "sửa"}
STEP_MAX = 200


def describe_event(line: str, cwd: Path) -> str | None:
    """Một dòng JSONL của `codex exec --json` -> câu ngắn cho người xem trang plan-view; None nếu không đáng hiện."""
    try:
        ev = json.loads(line)
        item, started = ev["item"], ev["type"] == "item.started"
        kind = item["type"]
        if kind == "command_execution":
            m = _SHELL_WRAP.match(item["command"])
            cmd = (m.group(1).strip().strip("'\"") if m else item["command"]).strip()
            if started:
                text = f"Chạy lệnh: {cmd}"
            elif item.get("exit_code"):
                text = f"Lệnh lỗi (mã {item['exit_code']}): {cmd}"
            else:
                return None
        elif kind == "file_change" and not started:
            root = str(cwd.resolve()).replace("\\", "/").rstrip("/") + "/"
            names = []
            for c in item["changes"]:
                p = c["path"].replace("\\", "/")
                p = p[len(root):] if p.lower().startswith(root.lower()) else p
                names.append(f"{_KIND.get(c.get('kind'), 'sửa')} {p}")
            text = "File: " + ", ".join(names)
        elif kind == "agent_message" and not started and item.get("phase") != "final_answer":
            text = f"Codex nói: {item['text']}"
        elif kind == "web_search" and not started:
            text = f"Tìm web: {item.get('query', '')}"
        else:
            return None
    except (ValueError, KeyError, TypeError, AttributeError):  # định dạng lạ: bỏ qua
        return None
    text = redact(" ".join(text[: 20 * STEP_MAX].split()))  # che trước khi cắt, để không sót nửa đầu của khoá
    return text if len(text) <= STEP_MAX else text[: STEP_MAX - 1] + "…"


# Giá trị đi thẳng vào argv của CLI: không được bắt đầu bằng '-' (nếu không sẽ thành một cờ,
# ví dụ session_id="--dangerously-bypass-approvals-and-sandbox" sẽ tắt sandbox).
_SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")


def check_session_id(session_id: str) -> str:
    if not _SESSION_RE.fullmatch(session_id or ""):
        raise ValueError(f"session_id không hợp lệ: {session_id!r} (lấy đúng session_id mà tool trả về)")
    return session_id


def check_model(model: str) -> str:
    if not _MODEL_RE.fullmatch(model):
        raise ValueError(f"Tên model không hợp lệ: {model!r}")
    return model


def model_args(model: str | None, effort: str | None) -> list[str]:
    """Cờ chọn model / mức suy luận. Không có gì thì không truyền cờ nào: Codex dùng cấu hình
    mặc định của nó (model mới nhất, effort trong ~/.codex/config.toml hoặc mặc định của Codex)."""
    args = []
    model = model or DEFAULT_MODEL
    effort = effort or DEFAULT_EFFORT
    if model:
        args += ["-m", check_model(model)]
    if effort:
        if not re.fullmatch(r"[a-z]+", effort):
            raise ValueError(f"reasoning_effort không hợp lệ: {effort!r} (ví dụ: low, medium, high)")
        args += ["-c", f"model_reasoning_effort={effort}"]
    return args


async def codex_exec(
    prompt: str,
    cwd: Path,
    sandbox: str,
    model: str | None,
    timeout: int,
    resume_session: str | None = None,
    effort: str | None = None,
    schema: dict | None = None,
    images: list[str] | None = None,
) -> dict:
    """`schema`: JSON Schema cho câu trả lời cuối; `codex_report` khi đó là chuỗi JSON theo schema.
    `images`: ảnh gửi kèm, đường dẫn đã qua images.check."""
    with tempfile.TemporaryDirectory() as tmp:
        last_msg_file = Path(tmp) / "last_message.md"
        cmd = [CODEX_BIN, "exec", "--json", "-o", str(last_msg_file), "--sandbox", sandbox]
        cmd += model_args(model, effort)
        if schema:
            schema_file = Path(tmp) / "schema.json"
            schema_file.write_text(json.dumps(schema), encoding="utf-8")
            cmd += ["--output-schema", str(schema_file)]
        if not await is_git_repo(cwd):
            cmd.append("--skip-git-repo-check")
        if resume_session:
            cmd += ["resume", check_session_id(resume_session)]
        cmd += [f"--image={p}" for p in images or []]  # có dấu "=": cờ này không nuốt mất "-" ở cuối
        cmd.append("-")  # đọc prompt từ stdin -> tránh giới hạn độ dài / lỗi dấu ngoặc trên Windows

        tell = on_progress.get()

        def on_line(line: str) -> None:
            if text := describe_event(line, cwd):
                tell(text)

        code, stdout, stderr = await run(
            cmd, cwd, stdin_text=prompt, timeout=timeout, **({"on_line": on_line} if tell else {})
        )
        session_id, errors = parse_jsonl(stdout)
        final = last_msg_file.read_text(encoding="utf-8", errors="replace") if last_msg_file.exists() else ""

    result = {
        "exit_code": code,
        "session_id": session_id or resume_session,
        "codex_report": redact(final) or "(Codex không trả về báo cáo cuối)",
        "errors": [redact(e) for e in errors],
        "stderr_tail": redact(stderr[-4000:])[-2000:] if code != 0 else "",
    }
    if usage := parse_usage(stdout):
        result["session_usage"] = usage
    if timed_out(code, stderr):
        result["timed_out"] = True
        if result["session_id"]:
            result["hint"] = "Codex bị dừng vì hết giờ; phần đã làm vẫn còn. Có thể codex_followup để làm tiếp."
    if not result["session_id"]:
        result["warning"] = (
            "Không đọc được session_id từ output của Codex (có thể Codex đã đổi tên sự kiện JSONL), "
            "nên codex_followup sẽ không dùng được cho lần chạy này. Hãy giao lại việc bằng codex_run_plan."
        )
    return result
