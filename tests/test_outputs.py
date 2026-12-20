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

    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None):
        return {"exit_code": 0, "session_id": "s", "codex_report": long_report, "errors": [], "stderr_tail": ""}

    monkeypatch.setattr(tools, "codex_exec", fake)
    out = asyncio.run(tools.codex_run_plan("do it", str(repo)))
    assert len(out["codex_report"]) < 2200 and out["codex_report"].endswith("- need X")
    assert Path(out["report_log"]).read_text(encoding="utf-8") == long_report


def test_model_args_default_passes_nothing(monkeypatch):
    from codex_bridge import codex

    monkeypatch.setattr(codex, "DEFAULT_MODEL", None)
    monkeypatch.setattr(codex, "DEFAULT_EFFORT", None)
    assert codex.model_args(None, None) == []  # Codex tự dùng model mới nhất + effort mặc định
    assert codex.model_args("m1", "high") == ["-m", "m1", "-c", "model_reasoning_effort=high"]
    monkeypatch.setattr(codex, "DEFAULT_EFFORT", "low")
    assert codex.model_args(None, None) == ["-c", "model_reasoning_effort=low"]
    with pytest.raises(ValueError):
        codex.model_args(None, "High!")


def _logs(d: Path, month: str, n: int) -> None:
    for i in range(n):
        (d / f"{month}01-0000{i:02d}-report.md").write_text("x" * 2000, encoding="utf-8")


def test_rotate_logs_zips_old_logs_then_deletes_oldest_archive(tmp_path):
    import zipfile

    from codex_bridge.workspace import rotate_logs

    _logs(tmp_path, "202610", 10)
    _logs(tmp_path, "202611", 10)
    (tmp_path / ".gitignore").write_text("*\n")
    out = rotate_logs(tmp_path, keep=4, max_mb=100)
    assert out == {"archived": 16, "deleted_archives": []}
    loose = sorted(f.name for f in tmp_path.glob("2026*.md"))
    assert len(loose) == 4 and all(n.startswith("202611") for n in loose)  # giữ file mới nhất
    assert len(zipfile.ZipFile(tmp_path / "archive-202610.zip").namelist()) == 10
    assert (tmp_path / ".gitignore").exists()

    out = rotate_logs(tmp_path, keep=4, max_mb=0.000001)  # vượt dung lượng: xoá file nén cũ nhất
    assert out["deleted_archives"] == ["archive-202610.zip"]
    assert (tmp_path / "archive-202611.zip").exists()  # luôn giữ file nén mới nhất


def test_rotate_logs_waits_for_a_batch(tmp_path):
    from codex_bridge.workspace import LOG_BATCH, rotate_logs

    _logs(tmp_path, "202612", 4 + LOG_BATCH)
    assert rotate_logs(tmp_path, keep=4, max_mb=100)["archived"] == 0


def test_save_log_never_overwrites_same_second(tmp_path):
    from codex_bridge.workspace import save_log

    paths = [save_log(tmp_path, "report", f"r{i}") for i in range(3)]  # cùng giây, cùng loại
    assert len(set(paths)) == 3
    assert [Path(p).read_text(encoding="utf-8") for p in paths] == ["r0", "r1", "r2"]


def test_git_summary_keeps_vietnamese_file_names(repo):
    from codex_bridge.git import git_summary

    (repo / "báo_cáo.py").write_text("x = 1\n", encoding="utf-8")
    out = asyncio.run(git_summary(repo))
    assert any("báo_cáo.py" in line for line in out["changed_files"])


def test_brief_keeps_only_the_problems_section():
    from codex_bridge.workspace import BRIEF_CHARS, brief

    report = "## Done\n- did x\n## Files changed\n- a.py\n## Problems / questions for the planner\n- step 3 unclear\n"
    assert brief(report) == "- step 3 unclear"
    tester = "## Tests added\n- t.py\n## Concerns about the implementation\n- none"
    assert brief(tester) == "- none"
    review = "## Issues\n- a.py:1 bug -> fix\nVERDICT: CHANGES_REQUESTED"
    assert brief(review) == "- a.py:1 bug -> fix\nVERDICT: CHANGES_REQUESTED"
    assert len(brief("x" * 5000)) < BRIEF_CHARS + 100  # không có mục nào: rút gọn cả báo cáo
