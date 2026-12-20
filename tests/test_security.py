"""Test các rào chắn bảo mật: Codex/agy và nội dung chúng trả về là không tin cậy. Không gọi Codex thật."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import codex, tools
from codex_bridge import worktree as wt
from codex_bridge.agy import agy_args
from codex_bridge.git import branch_diff
from codex_bridge.process import _CappedBuffer, run
from codex_bridge.workspace import list_logs, save_log


def _git(d: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=d, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    d = tmp_path / "repo"
    d.mkdir()
    (d / "a.py").write_text("x = 1\n")
    _git(d, "init", "-q")
    _git(d, "config", "user.email", "t@t")
    _git(d, "config", "user.name", "t")
    _git(d, "add", ".")
    _git(d, "commit", "-qm", "init")
    return d


def _symlink_dir(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:  # Windows không có quyền tạo symlink: dùng junction (không cần quyền admin)
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


# --- argv injection -----------------------------------------------------------


@pytest.mark.parametrize("bad", ["--dangerously-bypass-approvals-and-sandbox", "-c", "", "a b", "x;y"])
def test_session_id_cannot_be_a_flag(bad):
    with pytest.raises(ValueError):
        codex.check_session_id(bad)


def test_session_id_accepts_real_ids():
    assert codex.check_session_id("019a8f3e-1b2c-7d4e-9f00-123456789abc")


def test_codex_exec_rejects_bad_session_before_running(tmp_path, monkeypatch):
    async def must_not_run(*a, **k):
        raise AssertionError("không được chạy Codex")

    monkeypatch.setattr(codex, "run", must_not_run)
    monkeypatch.setattr(codex, "is_git_repo", lambda cwd: asyncio.sleep(0, False))
    with pytest.raises(ValueError):
        asyncio.run(codex.codex_exec("x", tmp_path, "read-only", None, 5, resume_session="--yolo"))


def test_followup_tool_rejects_bad_session(tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(tools.codex_followup("--yolo", "fix it", str(tmp_path)))
    assert not (tmp_path / ".codex-bridge").exists()  # bị từ chối trước khi ghi log


@pytest.mark.parametrize("bad", ["--full-auto", "-x", "a b"])
def test_model_cannot_be_a_flag(bad):
    with pytest.raises(ValueError):
        codex.model_args(bad, None)
    with pytest.raises(ValueError):
        agy_args(bad, None)


def test_model_accepts_normal_names():
    assert codex.model_args("gpt-5.5-codex", None) == ["-m", "gpt-5.5-codex"]
    assert agy_args("gemini-4-carbon-medium", None) == ["--model=gemini-4-carbon-medium"]


def test_branch_cannot_be_a_flag(repo):
    with pytest.raises(ValueError, match="nhánh"):
        asyncio.run(branch_diff(repo, "--output=x", 1000))


# --- hook trong worktree ----------------------------------------------------------


def test_commit_all_does_not_run_repo_hooks(repo):
    # Như husky: hooksPath trỏ vào thư mục trong repo, mà Codex sửa được.
    hooks = repo / ".husky"
    hooks.mkdir()
    marker = repo.parent / "hook-ran.txt"
    for name in ("pre-commit", "post-commit", "prepare-commit-msg", "commit-msg"):
        (hooks / name).write_text(f"#!/bin/sh\necho {name} >> '{marker.as_posix()}'\n", newline="\n")
        (hooks / name).chmod(0o755)
    _git(repo, "config", "core.hooksPath", ".husky")
    (repo / "b.py").write_text("y = 2\n")
    sha = asyncio.run(wt.commit_all(repo, "chore(codex): test"))
    assert sha
    assert not marker.exists(), marker.read_text() if marker.exists() else ""


# --- thư mục log là symlink -------------------------------------------------------


def test_save_log_refuses_symlinked_log_dir(tmp_path):
    project, outside = tmp_path / "p", tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    victim = outside / "20250101-000000-x.md"
    victim.write_text("secret")
    _symlink_dir(project / ".codex-bridge", outside)
    with pytest.raises(ValueError, match="symlink"):
        save_log(project, "plan", "x")
    with pytest.raises(ValueError, match="symlink"):
        list_logs(project, 10)
    assert [f.name for f in outside.iterdir()] == [victim.name]


def test_list_logs_skips_symlinked_files(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOKEN=abc")
    save_log(tmp_path, "plan", "hello")
    link = tmp_path / ".codex-bridge" / "99999999-000000-leak.md"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("không có quyền tạo symlink file")
    previews = " ".join(item["preview"] for item in list_logs(tmp_path, 10))
    assert "hello" in previews and "TOKEN" not in previews


# --- giới hạn tham số và output ---------------------------------------------------


def test_numeric_params_are_clamped():
    assert tools._timeout(-5) == 10 and tools._timeout(10**9) == tools.MAX_TIMEOUT
    assert tools._chars(0) == 1000
    assert tools._clamp(500, 1, 100) == 100


def test_capped_buffer_keeps_head_and_tail():
    buf = _CappedBuffer(limit=100)
    buf.extend(b'{"type":"thread.started","thread_id":"s1"}\n')
    for i in range(1000):
        buf.extend(f"line {i}\n".encode())
    text = buf.text()
    assert len(buf.head) + len(buf.tail) <= 100
    assert text.startswith('{"type":"thread.started"') and text.endswith("line 999\n")
    assert "bỏ" in text


def test_run_caps_huge_output(tmp_path, monkeypatch):
    import codex_bridge.process as process

    monkeypatch.setattr(process, "MAX_OUTPUT_BYTES", 64 * 1024)
    spam = "import sys\nfor i in range(200000): sys.stdout.write('x' * 50 + '\\n')\nprint('END')"
    code, out, _ = asyncio.run(run([sys.executable, "-c", spam], tmp_path, timeout=60))
    assert code == 0 and len(out) < 70 * 1024 and out.rstrip().endswith("END")
