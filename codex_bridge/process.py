"""Chạy tiến trình con bất đồng bộ, có stdin và giới hạn thời gian.

Hết giờ hoặc bị huỷ (người dùng bấm Esc trong Claude) thì dừng CẢ CÂY tiến trình: trên Windows
`codex` là codex.cmd -> node, chỉ kill tiến trình con trực tiếp thì node (Codex) vẫn chạy và sửa file.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
from pathlib import Path

TIMEOUT_CODE = -1
TIMEOUT_MSG = "Hết thời gian chờ"
# Tối đa số byte giữ trong RAM cho MỖI luồng stdout/stderr: lệnh in ra vô hạn không làm cạn RAM server.
MAX_OUTPUT_BYTES = 16 * 1024 * 1024


class _CappedBuffer:
    """Giữ phần đầu và phần cuối của output, bỏ khúc giữa khi vượt `limit` byte.

    Đầu: Codex in session id (`thread.started`) ở dòng đầu. Cuối: lỗi, kết quả test, sự kiện `result` của agy.
    """

    def __init__(self, limit: int | None = None):
        self.limit = MAX_OUTPUT_BYTES if limit is None else limit
        self.head = bytearray()
        self.tail = bytearray()
        self.dropped = 0

    def extend(self, chunk: bytes) -> None:
        room = self.limit // 2 - len(self.head)
        if room > 0:
            self.head.extend(chunk[:room])
            chunk = chunk[room:]
        self.tail.extend(chunk)
        extra = len(self.tail) - (self.limit - self.limit // 2)
        if extra > 0:
            del self.tail[:extra]
            self.dropped += extra

    def text(self) -> str:
        if not self.dropped:
            return (self.head + self.tail).decode("utf-8", "replace")
        mid = f"\n[... bỏ {self.dropped} byte output ở giữa ...]\n"
        # Cắt tail ở đầu dòng để không để lại nửa dòng JSON.
        tail = self.tail[self.tail.find(b"\n") + 1 :] if b"\n" in self.tail else self.tail
        return self.head.decode("utf-8", "replace") + mid + tail.decode("utf-8", "replace")


def timed_out(code: int, err: str) -> bool:
    """Kết quả của run() có phải do hết giờ không."""
    return code == TIMEOUT_CODE and TIMEOUT_MSG in err


def _group_kwargs() -> dict:
    """Cho tiến trình con một nhóm riêng để dừng được cả cây mà không đụng tới server."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Dừng tiến trình và mọi tiến trình cháu. Đồng bộ để chạy được cả khi task đang bị huỷ."""
    try:
        if os.name == "nt":
            taskkill = shutil.which("taskkill") or "taskkill"
            subprocess.run([taskkill, "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except (ProcessLookupError, OSError):
        pass


async def run(cmd: list[str], cwd: Path, stdin_text: str | None = None, timeout: int = 60) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **_group_kwargs(),
    )
    out_buf, err_buf = _CappedBuffer(), _CappedBuffer()

    async def pump(stream: asyncio.StreamReader, buf: _CappedBuffer) -> None:
        while chunk := await stream.read(65536):
            buf.extend(chunk)

    async def feed() -> None:
        if stdin_text is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(stdin_text.encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # tiến trình thoát trước khi đọc hết stdin
        finally:
            proc.stdin.close()

    async def main() -> int:
        await asyncio.gather(feed(), pump(proc.stdout, out_buf), pump(proc.stderr, err_buf))
        return await proc.wait()

    def text(buf: _CappedBuffer) -> str:
        return buf.text()

    task = asyncio.ensure_future(main())
    try:
        # shield: hết giờ thì vẫn giữ task để đọc nốt phần output còn trong ống sau khi kill.
        code = await asyncio.wait_for(asyncio.shield(task), timeout)
    except asyncio.TimeoutError:
        _kill_tree(proc)
        try:
            await asyncio.wait_for(task, 5)
        except BaseException:  # ống vẫn bị giữ mở hoặc lỗi khác: bỏ, trả phần đã đọc được
            task.cancel()
        msg = f"{TIMEOUT_MSG} ({timeout}s), đã dừng tiến trình và các tiến trình con."
        err = text(err_buf)
        return TIMEOUT_CODE, text(out_buf), f"{err}\n{msg}" if err.strip() else msg
    except BaseException:  # bị huỷ (CancelledError) hoặc lỗi bất ngờ: không để Codex chạy mồ côi
        _kill_tree(proc)
        task.cancel()
        raise
    return code or 0, text(out_buf), text(err_buf)
