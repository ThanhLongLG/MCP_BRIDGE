"""Chạy lệnh kiểm tra bất kỳ (test, build, ffprobe, ...). Exit code 0 = đạt.

Lệnh chạy trực tiếp bằng tiến trình con, không qua Codex, nên không tốn hạn mức Codex hay Claude.
Không qua shell: không có `&&`, `|`, chuyển hướng; cần nhiều bước thì gọi một script.
"""

from __future__ import annotations

import os
import shlex
import shutil
from pathlib import Path

from .config import VERIFY_ALLOW, VERIFY_TAIL_LINES, VERIFY_TIMEOUT
from .process import run, timed_out
from .redact import redact
from .workspace import save_log


# npm, npx, yarn... trên Windows là file .cmd: Windows luôn chạy chúng qua cmd.exe, nơi các ký tự này
# có nghĩa đặc biệt ("npm test & del x" sẽ chạy cả lệnh thứ hai, vượt CODEX_VERIFY_ALLOW).
_CMD_META = set('&|<>^%"\r\n')


def parse_cmd(cmd: str) -> list[str]:
    """Tách lệnh thành argv và kiểm tra chương trình có trong CODEX_VERIFY_ALLOW."""
    if os.name == "nt":
        argv = [a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a for a in shlex.split(cmd, posix=False)]
    else:
        argv = shlex.split(cmd)
    if not argv:
        raise ValueError("Lệnh kiểm tra rỗng.")
    prog = Path(argv[0]).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        if prog.endswith(ext):
            prog = prog[: -len(ext)]
    if prog not in VERIFY_ALLOW:
        raise ValueError(
            f"'{argv[0]}' không nằm trong CODEX_VERIFY_ALLOW ({', '.join(VERIFY_ALLOW)}). "
            "Thêm vào biến môi trường đó nếu thật sự cần."
        )
    # Trên Windows, npm/npx là file .cmd: phải tìm đường dẫn đầy đủ thì mới chạy được không qua shell.
    argv[0] = shutil.which(argv[0]) or argv[0]
    if argv[0].lower().endswith((".cmd", ".bat")):
        bad = [a for a in argv[1:] if _CMD_META.intersection(a)]
        if bad:
            raise ValueError(
                f"{bad[0]!r} có ký tự đặc biệt của cmd.exe (& | < > ^ % \"), không dùng được với {Path(argv[0]).name}. "
                "Đưa lệnh vào một script trong package.json (hoặc file .py) rồi gọi script đó."
            )
    return argv


async def run_verify(cmd: str, cwd: Path, timeout: int = VERIFY_TIMEOUT, label: str = "verify") -> dict:
    argv = parse_cmd(cmd)
    try:
        code, out, err = await run(argv, cwd, timeout=timeout)
    except OSError as e:  # không tìm thấy chương trình, không có quyền chạy, ...
        code, out, err = 127, "", f"Không chạy được lệnh kiểm tra: {e}"
    is_timeout = timed_out(code, err)
    full = f"$ {cmd}\n(exit {code})\n\n--- stdout ---\n{out}\n--- stderr ---\n{err}"
    lines = (out + ("\n" + err if err.strip() else "")).strip().splitlines()
    return {
        "cmd": cmd,
        "passed": code == 0,
        "exit_code": code,
        "timed_out": is_timeout,
        # Che trên đoạn dài hơn rồi mới cắt, để không cắt ngang một khoá nhiều dòng.
        "output_tail": "\n".join(redact("\n".join(lines[-3 * VERIFY_TAIL_LINES:])).splitlines()[-VERIFY_TAIL_LINES:]),
        "log": save_log(cwd, label, full, ext="log"),
    }
