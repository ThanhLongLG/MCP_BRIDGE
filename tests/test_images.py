"""Test gửi ảnh kèm cho Codex/agy: không gọi agent thật, không tốn hạn mức."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest

from codex_bridge import agy, codex, images, tools
from codex_bridge.config import PLAN_HEADER


@pytest.fixture
def work(tmp_path: Path) -> Path:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.png").write_bytes(b"png")
    (tmp_path / "out" / "b.JPG").write_bytes(b"jpg")
    return tmp_path


def _codex_cmd(monkeypatch, cwd: Path, **kw) -> list[str]:
    """Lệnh mà codex_exec chạy, bỏ đường dẫn file tạm sau -o (mỗi lần một khác)."""
    seen = {}

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60, **_):
        seen["cmd"], seen["stdin"] = list(cmd), stdin_text
        return 0, '{"type":"thread.started","thread_id":"s1"}\n', ""

    monkeypatch.setattr(codex, "run", fake_run)
    asyncio.run(codex.codex_exec("làm đi", cwd, "workspace-write", None, 60, **kw))
    cmd = seen["cmd"]
    cmd[cmd.index("-o") + 1] = "<tmp>"
    assert seen["stdin"] == "làm đi"
    return cmd


def test_codex_command_is_unchanged_without_images(work, monkeypatch):
    base = [codex.CODEX_BIN, "exec", "--json", "-o", "<tmp>", "--sandbox", "workspace-write"]
    monkeypatch.setattr(codex, "DEFAULT_MODEL", None)
    monkeypatch.setattr(codex, "DEFAULT_EFFORT", None)
    assert _codex_cmd(monkeypatch, work) == [*base, "--skip-git-repo-check", "-"]
    assert _codex_cmd(monkeypatch, work, resume_session="s1") == [*base, "--skip-git-repo-check", "resume", "s1", "-"]


def test_codex_gets_image_flags_before_the_stdin_dash(work, monkeypatch):
    flags = ["--image=out/a.png", "--image=out/b.JPG"]
    assert _codex_cmd(monkeypatch, work, images=["out/a.png", "out/b.JPG"])[-3:] == [*flags, "-"]
    assert _codex_cmd(monkeypatch, work, resume_session="s1", images=["out/a.png"])[-4:] == ["resume", "s1", flags[0], "-"]


def test_agy_prompt_lists_images_only_when_given(work, monkeypatch):
    sent = []

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60):
        sent.append((cmd, json.loads(stdin_text)["message"]["content"]))
        return 0, '{"event":"result","result":{"status":"SUCCESS","response":"ok","conversation_id":"c"}}\n', ""

    monkeypatch.setattr(agy, "run", fake_run)
    asyncio.run(agy.agy_exec("sửa", work, None, 60, writes=True))
    asyncio.run(agy.agy_exec("sửa", work, None, 60, writes=True, images=["out/a.png"]))
    assert sent[0][0] == sent[1][0]
    assert sent[0][1] == agy.NO_COMMANDS_EDIT + "sửa"
    assert sent[1][1] == agy.NO_COMMANDS_EDIT + "sửa" + agy.IMAGES + "- out/a.png\n"


def test_check_returns_paths_relative_to_working_dir(work):
    assert images.check(work, None) == [] and images.check(work, []) == []
    assert images.check(work, ["out/../out/a.png", str(work / "out" / "b.JPG")]) == ["out/a.png", "out/b.JPG"]


@pytest.mark.parametrize("bad", ["../x.png", "out/thieu.png", "out", "a.txt", "out/a,b.png", "out/a&b.png", "out/%PATH%.png"])
def test_check_rejects_bad_images(work, bad):
    (work.parent / "x.png").write_bytes(b"png")
    (work / "a.txt").write_text("x")
    for name in ("a,b.png", "a&b.png", "%PATH%.png"):
        (work / "out" / name).write_bytes(b"png")
    with pytest.raises(ValueError):
        images.check(work, [bad])


def test_check_rejects_too_many_or_too_large(work, monkeypatch):
    with pytest.raises(ValueError, match="Tối đa"):
        images.check(work, ["out/a.png"] * (images.IMAGES_MAX + 1))
    monkeypatch.setattr(images, "IMAGE_MAX_MB", 0)
    with pytest.raises(ValueError, match="lớn hơn"):
        images.check(work, ["out/a.png"])


def test_check_rejects_link_that_leaves_the_project(tmp_path):
    inside, outside = tmp_path / "du-an", tmp_path / "ngoai"
    inside.mkdir()
    outside.mkdir()
    (outside / "rieng.png").write_bytes(b"png")
    if os.name == "nt":  # junction không cần quyền admin như symlink
        subprocess.run(["cmd", "/c", "mklink", "/J", str(inside / "out"), str(outside)], check=True, capture_output=True)
    else:
        (inside / "out").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="working_dir"):
        images.check(inside, ["out/rieng.png"])


def test_tools_pass_images_only_when_given(work, monkeypatch):
    calls = []

    async def fake_exec(prompt, cwd, sandbox, model, timeout, **kw):
        calls.append((prompt, kw))
        return {"exit_code": 0, "session_id": "s1", "codex_report": "## Done\n- ok", "errors": [], "stderr_tail": ""}

    monkeypatch.setattr(tools, "codex_exec", fake_exec)
    d = str(work)
    asyncio.run(tools.codex_run_plan("p", d))
    asyncio.run(tools.codex_followup("s1", "m", d))
    asyncio.run(tools.codex_run_plan("p", d, images=["out/a.png"]))
    asyncio.run(tools.codex_followup("s1", "m", d, images=["out/a.png"]))
    assert [kw.get("images", "không có") for _, kw in calls] == ["không có", "không có", ["out/a.png"], ["out/a.png"]]
    assert [p for p, _ in calls] == [PLAN_HEADER + "p", "m"] * 2


def test_bad_image_stops_before_spending_a_codex_call(work, monkeypatch):
    async def never(*a, **kw):
        raise AssertionError("không được gọi Codex")

    monkeypatch.setattr(tools, "codex_exec", never)
    with pytest.raises(ValueError, match="Không thấy ảnh"):
        asyncio.run(tools.codex_run_plan("p", str(work), images=["out/thieu.png"]))
