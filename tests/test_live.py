"""Trang plan-view phải cho biết đang giao việc gì và Codex đang làm tới đâu. Không gọi Codex thật."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import codex, parallel, process, team, tools, viz
from codex_bridge.codex import describe_event
from codex_bridge.parallel import ParallelTask

PASS = f"{Path(sys.executable).as_posix()} -c pass"
PWSH = '"C:\\\\Windows\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe" -Command '


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "app"
    r.mkdir()
    (r / "a.py").write_text("v0\n")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"]):
        subprocess.run(["git", *args], cwd=r, check=True, capture_output=True)
    return r


def _plan(root: Path) -> dict:
    return viz._load(root / ".codex-bridge" / "plan.js")


def _event(kind: str, item: dict) -> str:
    return json.dumps({"type": f"item.{kind}", "item": item})


# --- sự kiện Codex -> câu ngắn (mẫu lấy từ Codex CLI 0.179.0) -----------------------------------------


def test_describe_event(tmp_path):
    def d(kind, **item):
        return describe_event(_event(kind, item), tmp_path)

    cmd = {"type": "command_execution", "command": PWSH.replace("\\\\", "\\") + "'python -m unittest'"}
    assert d("started", **cmd, exit_code=None) == "Chạy lệnh: python -m unittest"
    assert d("completed", **cmd, exit_code=0) is None
    assert d("completed", **cmd, exit_code=1) == "Lệnh lỗi (mã 1): python -m unittest"
    assert d("started", type="command_execution", command="/bin/bash -lc 'ls src'") == "Chạy lệnh: ls src"
    assert d("started", type="command_execution", command="git status") == "Chạy lệnh: git status"
    changes = [{"path": str(tmp_path / "src" / "a.py"), "kind": "update"}, {"path": "b.py", "kind": "add"}]
    assert d("completed", type="file_change", changes=changes) == "File: sửa src/a.py, tạo b.py"
    assert d("completed", type="agent_message", text="I will\ncheck it.", phase="commentary") == "Codex nói: I will check it."
    assert d("completed", type="agent_message", text="Done", phase="final_answer") is None
    assert len(d("started", type="command_execution", command="x" * 5000)) == codex.STEP_MAX


@pytest.mark.parametrize("line", ["", "not json", "[]", "1", "null", '{"type":"turn.started"}', '{"type":"item.started","item":3}',
                                  '{"type":"item.started","item":{"type":"command_execution"}}',
                                  '{"type":"item.completed","item":{"type":"file_change","changes":[1]}}'])
def test_describe_event_ignores_unknown_lines(line, tmp_path):
    assert describe_event(line, tmp_path) is None


# --- đọc từng dòng lúc lệnh còn chạy -----------------------------------------------------------------


def test_run_streams_lines_before_the_command_ends(tmp_path):
    code = "import time\nprint('một', flush=True)\ntime.sleep(1.5)\nprint('hai', flush=True)"
    seen = []

    async def go():
        task = asyncio.ensure_future(process.run([sys.executable, "-X", "utf8", "-c", code], tmp_path, on_line=seen.append))
        while not seen and not task.done():
            await asyncio.sleep(0.05)
        early = not task.done()
        return early, await task

    early, (rc, out, _) = asyncio.run(go())
    assert early and rc == 0 and [s.strip() for s in seen] == ["một", "hai"] and out.split() == ["một", "hai"]


def test_lines_survive_split_chunks_huge_lines_and_broken_callbacks(monkeypatch):
    monkeypatch.setattr(process, "LINE_MAX", 10)
    seen = []
    lines = process._Lines(seen.append)
    for chunk in (b"ab", b"c\nde", b"f\n", b"x" * 8, b"y" * 8, b"z\nok\n"):
        lines.feed(chunk)
    assert seen == ["abc", "def", "ok"]

    def broken(_):
        raise RuntimeError

    process._Lines(broken).feed(b"a\nb\n")


# --- lên trang -----------------------------------------------------------------------------------------


def _streaming_codex(monkeypatch, during):
    """Codex giả qua `codex.run`: phát sự kiện thật rồi gọi `during(cwd)` khi vẫn đang chạy."""
    monkeypatch.setattr(viz, "LIVE_SEC", 0.05)

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60, on_line=None):
        assert on_line, "đang ghi tiến độ thì phải đọc từng dòng"
        on_line(_event("started", {"type": "command_execution", "command": f"echo {cwd.name}"}))
        await asyncio.sleep(0.6)
        await during(cwd)
        Path(cmd[cmd.index("-o") + 1]).write_text("## Issues\n- none\nVERDICT: APPROVE", encoding="utf-8")
        return 0, '{"type":"thread.started","thread_id":"t"}', ""

    monkeypatch.setattr(codex, "run", fake_run)


def test_run_plan_shows_task_and_live_steps_while_running(repo, monkeypatch):
    mid = []

    async def during(_):
        mid.append(_plan(repo)["runs"][0])

    _streaming_codex(monkeypatch, during)
    asyncio.run(tools.codex_run_plan("Thêm giảm giá\n1. sửa a.py", str(repo)))
    run = mid[0]
    assert run["status"] == "running" and run["title"] == "Thêm giảm giá" and "1. sửa a.py" in run["task"]
    assert run["events"][0]["state"] == "running"
    assert [s["text"] for s in run["events"][0]["live"]] == ["Chạy lệnh: echo app"]
    after = _plan(repo)["runs"][0]
    assert after["status"] == "done" and after["events"][0]["live"] and process.on_progress.get() is None


def test_team_shows_which_role_is_working(repo, monkeypatch):
    mid = []

    async def during(_):
        mid.append([(e["title"], [s["text"] for s in e.get("live", [])])
                    for e in _plan(repo)["runs"][0]["events"] if e["state"] == "running"])

    _streaming_codex(monkeypatch, during)
    out = asyncio.run(team.run_team("Mục tiêu", "kế hoạch chi tiết", repo, PASS))
    assert out["status"] == "passed"
    assert mid == [[(r, ["Chạy lệnh: echo app"])] for r in ("implementer", "tester", "reviewer")]
    assert _plan(repo)["runs"][0]["task"] == "kế hoạch chi tiết"


def test_parallel_tasks_keep_their_own_live_steps(repo, monkeypatch):
    async def during(_):
        pass

    _streaming_codex(monkeypatch, during)
    asyncio.run(parallel.run_parallel(repo, [ParallelTask(name="mot", plan="plan một"), ParallelTask(name="hai", plan="plan hai")]))
    events = {e["title"]: e for e in _plan(repo)["runs"][0]["events"]}
    assert {n: ([s["text"] for s in e["live"]], e["task"]) for n, e in events.items()} == {
        "mot": (["Chạy lệnh: echo mot"], "plan một"), "hai": (["Chạy lệnh: echo hai"], "plan hai")}


def test_live_never_breaks_the_tool(repo, monkeypatch):
    async def during(_):
        pass

    _streaming_codex(monkeypatch, during)

    real, calls = viz._save, []

    def boom(path, plan):  # hỏng sau khi lần chạy đã mở (run_start, run_event)
        calls.append(1)
        if len(calls) > 2:
            raise OSError("đĩa đầy")
        real(path, plan)

    monkeypatch.setattr(viz, "_save", boom)
    assert asyncio.run(tools.codex_run_plan("p", str(repo)))["exit_code"] == 0
    assert len(calls) > 3


def test_save_retries_while_the_browser_holds_the_file(tmp_path, monkeypatch):
    real, calls = viz.os.replace, []

    def busy(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError
        real(a, b)

    monkeypatch.setattr(viz.os, "replace", busy)
    viz._save(tmp_path / "plan.js", {"steps": []})
    assert len(calls) == 3 and _load_ok(tmp_path / "plan.js")


def _load_ok(p: Path) -> bool:
    return viz._load(p) == {"steps": []}


def test_hook_keeps_progress_written_while_git_was_running(repo, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import plan_touch

    log = repo / ".codex-bridge"
    log.mkdir()
    (log / "plan.js").write_text('window.PLAN = {"steps": [], "runs": []};', encoding="utf-8")
    (repo / "a.py").write_text("v1\n")
    real = plan_touch.file_diff

    def slow(root, rel):  # server ghi tiến độ đúng lúc hook đang chạy git
        (log / "plan.js").write_text('window.PLAN = {"steps": [], "runs": [{"id": "x"}]};', encoding="utf-8")
        return real(root, rel)

    monkeypatch.setattr(plan_touch, "file_diff", slow)
    assert plan_touch.record({"tool_name": "Edit", "tool_input": {"file_path": str(repo / "a.py")}}, repo, "2026-01-01 00:00:00")
    plan = _plan(repo)
    assert plan["runs"] == [{"id": "x"}] and plan["edits"][0]["file"] == "a.py" and plan["tree"]
