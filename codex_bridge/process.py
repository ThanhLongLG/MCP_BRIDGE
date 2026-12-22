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
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

TIMEOUT_CODE = -1
TIMEOUT_MSG = "Hết thời gian chờ"
LEFTOVER_MSG = "[codex-bridge] Lệnh đã thoát nhưng để lại tiến trình nền còn giữ output: đã dừng tiến trình đó."
PIPE_GRACE = 3  # giây chờ ống đóng sau khi lệnh đã thoát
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


_CREATE_SUSPENDED = 0x4


def _group_kwargs() -> dict:
    """Cho tiến trình con một nhóm riêng để dừng được cả cây mà không đụng tới server.

    Windows: tạo ở trạng thái tạm dừng, `_Job` gắn job xong mới cho chạy. Nếu để chạy ngay, nó có thể
    mở tiến trình cháu trước khi được gắn job, và tiến trình cháu đó sẽ không dừng được.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED}
    return {"start_new_session": True}


class _Job:
    """Gắn tiến trình vừa tạo (đang tạm dừng) vào Job Object của Windows rồi cho chạy.

    Job dừng được tiến trình cháu cả khi tiến trình cha đã thoát (`taskkill /T` lần theo cha -> con nên
    lúc đó không tìm ra). Hệ điều hành khác dùng nhóm tiến trình, lớp này bỏ trống.

    Không đặt cờ "đóng job thì giết hết": lệnh kết thúc bình thường không bị đụng tới. Không gắn được job
    thì còn lại cách cũ là `taskkill`; nhưng không cho tiến trình chạy tiếp được thì báo lỗi ngay.
    """

    def __init__(self, pid: int):
        self.handle = None
        if os.name != "nt":
            return
        k32 = _kernel32()
        job = k32.CreateJobObjectW(None, None)
        # PROCESS_TERMINATE | PROCESS_SET_QUOTA | PROCESS_SUSPEND_RESUME
        proc = k32.OpenProcess(0x0001 | 0x0100 | 0x0800, False, pid)
        if job and proc and k32.AssignProcessToJobObject(job, proc):
            self.handle = job
        elif job:
            k32.CloseHandle(job)
        resumed = bool(proc) and _resume(proc)
        if proc:
            k32.CloseHandle(proc)
        if not resumed:
            self.close()
            raise OSError(f"Không khởi động được tiến trình {pid} (NtResumeProcess lỗi).")

    def kill(self) -> None:
        if self.handle:
            _kernel32().TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        if self.handle:
            _kernel32().CloseHandle(self.handle)
            self.handle = None


def _resume(handle: int) -> bool:
    import ctypes
    from ctypes import wintypes as w

    fn = ctypes.WinDLL("ntdll").NtResumeProcess
    fn.restype, fn.argtypes = ctypes.c_long, [w.HANDLE]
    return fn(handle) >= 0  # NTSTATUS âm = lỗi


def _kernel32():
    """kernel32 với kiểu tham số khai báo đủ: mặc định ctypes cắt HANDLE còn 32 bit."""
    import ctypes
    from ctypes import wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, res, args in (
        ("CreateJobObjectW", w.HANDLE, [w.LPVOID, w.LPCWSTR]),
        ("OpenProcess", w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
        ("AssignProcessToJobObject", w.BOOL, [w.HANDLE, w.HANDLE]),
        ("TerminateJobObject", w.BOOL, [w.HANDLE, w.UINT]),
        ("CloseHandle", w.BOOL, [w.HANDLE]),
    ):
        fn = getattr(k32, name)
        fn.restype, fn.argtypes = res, args
    return k32


def _kill_tree(proc: asyncio.subprocess.Process, job: _Job) -> None:
    """Dừng tiến trình và mọi tiến trình cháu. Đồng bộ để chạy được cả khi task đang bị huỷ."""
    job.kill()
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


# Agent đang chạy báo thao tác mới nhất (một dòng chữ) cho ai muốn nghe; viz.live đặt giá trị này.
# Là ContextVar nên các việc chạy song song (mỗi việc một asyncio task) không lẫn vào nhau.
on_progress: ContextVar[Callable[[str], None] | None] = ContextVar("on_progress", default=None)

LINE_MAX = 1_000_000  # byte; dòng dài hơn (output lệnh rất lớn) thì bỏ qua khi đọc trực tiếp


class _Lines:
    """Cắt luồng byte thành dòng và đưa từng dòng cho `callback`; lỗi của callback bị nuốt."""

    def __init__(self, callback: Callable[[str], None]) -> None:
        self._callback, self._buf, self._skip = callback, bytearray(), False

    def feed(self, chunk: bytes) -> None:
        *lines, rest = chunk.split(b"\n")
        for part in lines:
            self._buf += part
            line, skip = bytes(self._buf), self._skip
            self._buf.clear()
            self._skip = False
            if not skip and len(line) <= LINE_MAX:
                try:
                    self._callback(line.decode("utf-8", errors="replace"))
                except Exception:  # noqa: BLE001 - xem trực tiếp không được làm hỏng lệnh
                    pass
        self._buf += rest
        if len(self._buf) > LINE_MAX:
            self._buf.clear()
            self._skip = True


async def run(
    cmd: list[str],
    cwd: Path,
    stdin_text: str | None = None,
    timeout: int = 60,
    on_line: Callable[[str], None] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """`on_line`: nhận từng dòng stdout ngay khi có, để theo dõi lúc lệnh còn chạy.
    `env`: biến môi trường thêm vào (không thay thế) môi trường của server."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, **env} if env else None,
        **_group_kwargs(),
    )
    try:
        job = _Job(proc.pid)
    except BaseException:
        proc.kill()  # đang tạm dừng: không để lại tiến trình treo
        raise
    try:
        return await _communicate(proc, job, stdin_text, timeout, on_line)
    finally:
        job.close()


async def _communicate(
    proc: asyncio.subprocess.Process, job: _Job, stdin_text: str | None, timeout: int,
    on_line: Callable[[str], None] | None = None,
) -> tuple[int, str, str]:
    out_buf, err_buf = _CappedBuffer(), _CappedBuffer()
    leftover = False

    async def pump(stream: asyncio.StreamReader, buf: _CappedBuffer, lines: _Lines | None = None) -> None:
        while chunk := await stream.read(65536):
            buf.extend(chunk)
            if lines:
                lines.feed(chunk)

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

    async def exited() -> None:
        # Không dùng proc.wait(): vài phiên bản Python chỉ báo xong khi các ống cũng đã đóng.
        while proc.returncode is None:
            await asyncio.sleep(0.2)

    async def main() -> int:
        nonlocal leftover
        io = asyncio.ensure_future(asyncio.gather(
            feed(), pump(proc.stdout, out_buf, _Lines(on_line) if on_line else None), pump(proc.stderr, err_buf)
        ))
        io.add_done_callback(lambda f: f.cancelled() or f.exception())  # bị huỷ ở finally: khỏi in cảnh báo
        done = asyncio.ensure_future(exited())
        try:
            await asyncio.wait({io, done}, return_when=asyncio.FIRST_COMPLETED)
            if not io.done():  # lệnh đã thoát: đọc nốt phần còn trong ống
                await asyncio.wait({io}, timeout=PIPE_GRACE)
            if not io.done():  # một tiến trình nền (dev server...) còn giữ ống: dừng nó, không chờ hết giờ
                leftover = True
                _kill_tree(proc, job)
                await asyncio.wait({io}, timeout=5)
            if not io.done():
                return proc.returncode or 0
            await io  # ném lại lỗi đọc/ghi nếu có
            return await proc.wait()
        finally:
            io.cancel()
            done.cancel()

    def text(buf: _CappedBuffer) -> str:
        return buf.text()

    task = asyncio.ensure_future(main())
    try:
        # shield: hết giờ thì vẫn giữ task để đọc nốt phần output còn trong ống sau khi kill.
        code = await asyncio.wait_for(asyncio.shield(task), timeout)
    except asyncio.TimeoutError:
        _kill_tree(proc, job)
        try:
            await asyncio.wait_for(task, 5)
        except BaseException:  # ống vẫn bị giữ mở hoặc lỗi khác: bỏ, trả phần đã đọc được
            task.cancel()
        msg = f"{TIMEOUT_MSG} ({timeout}s), đã dừng tiến trình và các tiến trình con."
        err = text(err_buf)
        return TIMEOUT_CODE, text(out_buf), f"{err}\n{msg}" if err.strip() else msg
    except BaseException:  # bị huỷ (CancelledError) hoặc lỗi bất ngờ: không để Codex chạy mồ côi
        _kill_tree(proc, job)
        task.cancel()
        raise
    err = text(err_buf)
    if leftover:
        err = f"{err.rstrip()}\n{LEFTOVER_MSG}".lstrip()
    return code or 0, text(out_buf), err
