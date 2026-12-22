"""Test dừng cả cây tiến trình khi hết giờ / bị huỷ. Chạy được trên Windows và Linux."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

from codex_bridge import codex, process
from codex_bridge.process import LEFTOVER_MSG, TIMEOUT_CODE, run, timed_out

PY = sys.executable

# Tiến trình cha mở một tiến trình cháu. Cháu chờ 4 giây rồi ghi file `marker`:
# nếu còn sống sau khi bị dừng thì file sẽ xuất hiện.
GRANDCHILD = "import sys, time; time.sleep(4); open(sys.argv[1], 'w').write('alive'); time.sleep(60)"
PARENT = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])\n"
    "open(sys.argv[3], 'w').write('spawned')\n"
    "print('started', flush=True)\n"
    "time.sleep(60)\n"
)


def _tree_cmd(tmp: Path) -> tuple[list[str], Path, Path]:
    marker, spawned = tmp / "marker", tmp / "spawned"
    return [PY, "-c", PARENT, GRANDCHILD, str(marker), str(spawned)], marker, spawned


def _wait_for(path: Path, sec: float) -> bool:
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if path.exists():
            return True
        time.sleep(0.1)
    return path.exists()


def test_timeout_kills_grandchildren_and_keeps_partial_output(tmp_path):
    cmd, marker, spawned = _tree_cmd(tmp_path)
    code, out, err = asyncio.run(run(cmd, tmp_path, timeout=3))
    assert code == TIMEOUT_CODE and timed_out(code, err)
    assert spawned.exists(), "tiến trình cha chưa kịp mở tiến trình cháu: tăng timeout"
    assert "started" in out  # output đọc được trước khi hết giờ không bị bỏ
    assert not _wait_for(marker, 5), "tiến trình cháu vẫn chạy sau khi hết giờ"


def test_cancel_kills_grandchildren(tmp_path):
    cmd, marker, spawned = _tree_cmd(tmp_path)

    async def scenario():
        task = asyncio.ensure_future(run(cmd, tmp_path, timeout=60))
        for _ in range(100):  # chờ tới khi tiến trình cháu đã được mở
            if spawned.exists():
                break
            await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert spawned.exists()
    assert not _wait_for(marker, 5), "tiến trình cháu vẫn chạy sau khi huỷ"


def test_stdin_and_non_ascii(tmp_path):
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    code, out, err = asyncio.run(run([PY, "-c", echo], tmp_path, stdin_text="Xin chào, đường"))
    assert (code, out) == (0, "Xin chào, đường")
    assert not timed_out(code, err)


def test_codex_exec_timeout_keeps_session_id(tmp_path, monkeypatch):
    fake = (
        "import json, time\n"
        f"print(json.dumps({json.dumps({'type': 'thread.started', 'thread_id': 'sess-123'})}), flush=True)\n"
        "time.sleep(60)\n"
    )

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60):
        return await run([PY, "-c", fake], cwd, stdin_text=stdin_text, timeout=timeout)

    monkeypatch.setattr(codex, "run", fake_run)
    res = asyncio.run(codex.codex_exec("do it", tmp_path, "read-only", None, 3))
    assert res["timed_out"] is True and res["session_id"] == "sess-123"
    assert "hint" in res and "warning" not in res


# Lệnh thoát ngay với mã 3, để lại tiến trình nền (như dev server). argv[4]: tiến trình nền có giữ ống không.
LEAVES_BACKGROUND = (
    "import subprocess, sys\n"
    "out = None if sys.argv[4] == 'holds' else subprocess.DEVNULL\n"
    "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]], stdin=subprocess.DEVNULL, stdout=out, stderr=out)\n"
    "print('result', flush=True)\n"
    "sys.exit(3)\n"
)


def test_background_process_holding_output_does_not_hang_the_command(tmp_path, monkeypatch):
    class SlowJob(process._Job):  # gắn job chậm: tiến trình con vẫn không được kịp mở tiến trình cháu ngoài job
        def __init__(self, pid):
            time.sleep(1)
            super().__init__(pid)

    monkeypatch.setattr(process, "_Job", SlowJob)
    marker = tmp_path / "marker"
    child = "import sys, time; time.sleep(7); open(sys.argv[1], 'w').write('alive'); time.sleep(20)"
    t0 = time.monotonic()
    code, out, err = asyncio.run(run([PY, "-c", LEAVES_BACKGROUND, child, str(marker), "", "holds"], tmp_path, timeout=30))
    assert time.monotonic() - t0 < 15, "phải trả kết quả ngay sau khi lệnh thoát, không chờ hết giờ"
    assert code == 3 and out.strip() == "result" and LEFTOVER_MSG in err and not timed_out(code, err)
    assert not _wait_for(marker, 6), "tiến trình nền phải bị dừng dù tiến trình cha đã thoát"


def test_detached_background_process_is_left_alone(tmp_path):
    marker = tmp_path / "marker"
    child = "import sys, time; time.sleep(1); open(sys.argv[1], 'w').write('alive')"
    code, _, err = asyncio.run(run([PY, "-c", LEAVES_BACKGROUND, child, str(marker), "", "quiet"], tmp_path, timeout=30))
    assert code == 3 and err == ""
    assert _wait_for(marker, 10), "daemon không giữ output (vd. gradle daemon) không bị đụng tới"
