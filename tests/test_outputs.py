"""Test phần rút gọn kết quả trả về cho Claude (báo cáo, diff). Không gọi Codex thật."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from codex_bridge import tools
from codex_bridge.workspace import clip


def _git(d: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=d, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "b.py").write_text("y = 1\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return tmp_path


def test_clip_keeps_head_and_tail():
    text = "## Done\n" + "x" * 5000 + "\n## Problems / questions for the planner\n- none\nVERDICT: APPROVE"
    out = clip(text, 1000)
    assert len(out) < 1100
    assert out.startswith("## Done") and out.endswith("VERDICT: APPROVE")
    assert "bỏ" in out
    assert clip("short", 1000) == "short"


def test_review_changes_small_diff_is_returned_whole(repo):
    (repo / "a.py").write_text("x = 2\n")
    out = asyncio.run(tools.codex_review_changes(str(repo)))
    assert "+x = 2" in out["diff"] and out["truncated"] is False


def test_review_changes_large_diff_returns_stat_then_paths(repo):
    (repo / "a.py").write_text("".join(f"x{i} = {i}\n" for i in range(2000)))
    (repo / "b.py").write_text("y = 2\n")
    out = asyncio.run(tools.codex_review_changes(str(repo), max_chars=1000))
    assert out["diff"] is None and out["truncated"] is True
    assert "a.py" in out["diff_stat"] and "b.py" in out["diff_stat"] and "paths" in out["hint"]

    part = asyncio.run(tools.codex_review_changes(str(repo), paths=["b.py"], max_chars=1000))
    assert "+y = 2" in part["diff"] and "a.py" not in part["diff"]


def test_run_plan_clips_report_but_logs_full(repo, monkeypatch):
    long_report = "## Done\n" + "z" * 10000 + "\n## Problems / questions for the planner\n- need X"

    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None):
        return {"exit_code": 0, "session_id": "s", "codex_report": long_report, "errors": [], "stderr_tail": ""}

    monkeypatch.setattr(tools, "codex_exec", fake)
    out = asyncio.run(tools.codex_run_plan("do it", str(repo)))
    assert len(out["codex_report"]) < 2200 and out["codex_report"].endswith("- need X")
    assert Path(out["report_log"]).read_text(encoding="utf-8") == long_report
