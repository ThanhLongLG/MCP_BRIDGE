"""Kết quả `passed` phải đáng tin: chạy trong thư mục con của repo, và diff gửi cho reviewer.

Dùng Codex giả, không tốn hạn mức.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import team, tools
from codex_bridge.git import changed_paths, file_diffs, git_summary, review_diff

PY = Path(sys.executable).as_posix()
CHECK = "import sys\nstate = open('app.py').read().strip()\nprint(state)\nsys.exit(state != 'v2')\n"


def _git(d: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=d, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "app.py").write_text("v0\n")
    (tmp_path / "backend" / "check.py").write_text(CHECK)
    (tmp_path / "root.py").write_text("x\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def fake_codex(monkeypatch, act) -> list[str]:
    """`act(prompt, cwd, lượt)` sửa file và trả báo cáo; trả về danh sách prompt đã gửi."""
    prompts: list[str] = []

    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None, schema=None):
        prompts.append(prompt)
        report = act(prompt, cwd, len(prompts)) or "## Done\n- ok"
        return {"exit_code": 0, "session_id": "s", "codex_report": report, "errors": [], "stderr_tail": ""}

    monkeypatch.setattr(team, "codex_exec", fake)
    return prompts


def run(cwd: Path, verify: str = f"{PY} -c pass", **kw) -> dict:
    return asyncio.run(team.run_team("g", "p", cwd, verify, **kw))


# --- working_dir là thư mục con của repo -------------------------------------------------------


def test_subdir_fix_round_is_not_reported_as_stuck(repo, monkeypatch):
    fake_codex(monkeypatch, lambda p, cwd, n: (cwd / "app.py").write_text(f"v{n}\n") and None)
    out = run(repo / "backend", f"{PY} check.py", write_tests=False, review=False)
    assert out["status"] == "passed" and out["codex_calls"] == 2


def test_subdir_tester_touching_source_is_caught(repo, monkeypatch):
    def act(prompt, cwd, n):
        (cwd / "app.py").write_text("tester\n" if prompt.startswith("You are the TESTER") else "impl\n")

    fake_codex(monkeypatch, act)
    out = run(repo / "backend", review=False)
    assert out["status"] == "tester_touched_source" and out["tester_source_files"] == ["app.py"]


def test_subdir_paths_are_relative_and_scoped(repo):
    sub = repo / "backend"
    (sub / "app.py").write_text("v9\n" * 500)
    (sub / "mới.py").write_text("n\n", encoding="utf-8")
    (repo / "root.py").write_text("ngoài working_dir\n", encoding="utf-8")
    assert asyncio.run(changed_paths(sub)) == ["app.py", "mới.py"]
    diffs = asyncio.run(file_diffs(sub))
    assert [(p, new) for p, _, new in diffs] == [("app.py", False), ("mới.py", True)]
    assert diffs[0][1].startswith("diff --git a/app.py b/app.py")
    assert asyncio.run(git_summary(sub))["changed_files"] == [" M app.py", "?? mới.py"]

    # Đường dẫn trong diff_stat dùng lại được làm `paths`.
    big = asyncio.run(tools.codex_review_changes(str(sub), max_chars=1000))
    assert big["diff"] is None and big["diff_stat"].startswith("app.py")
    part = asyncio.run(tools.codex_review_changes(str(sub), paths=["app.py"], max_chars=5000))
    assert "+v9" in part["diff"]


def test_summary_keeps_status_columns_and_renames(repo):
    _git(repo, "mv", "backend/check.py", "backend/kiemtra.py")
    (repo / "backend" / "app.py").write_text("v1\n")
    assert asyncio.run(git_summary(repo))["changed_files"] == [
        " M backend/app.py", "R  backend/check.py -> backend/kiemtra.py"]
    assert asyncio.run(git_summary(repo / "backend"))["changed_files"] == [
        " M app.py", "R  check.py -> kiemtra.py"]


# --- diff gửi cho reviewer ---------------------------------------------------------------------


def test_reviewer_sees_new_file_content(repo, monkeypatch):
    def act(prompt, cwd, n):
        if prompt.startswith("You are the REVIEWER"):
            return "## Issues\n- none\n**VERDICT: APPROVE**"
        (cwd / "new.py").write_text("NEW_CONTENT = 1\n")

    prompts = fake_codex(monkeypatch, act)
    out = run(repo, write_tests=False)
    assert out["status"] == "passed" and out["codex_calls"] == 2
    assert "+NEW_CONTENT = 1" in prompts[-1] and "INCOMPLETE DIFF" not in prompts[-1]
    assert "diff_omitted" not in out["rounds"][0]["review"]


def test_reviewer_is_told_which_files_do_not_fit(repo, monkeypatch):
    def act(prompt, cwd, n):
        if prompt.startswith("You are the REVIEWER"):
            return "VERDICT: APPROVE"
        (cwd / "backend" / "app.py").write_text("lock line\n" * 5000)  # đứng đầu diff, quá lớn
        (cwd / "root.py").write_text("SMALL_CHANGE\n")
        (cwd / "huge_new.txt").write_text("z" * 200_000)

    prompts = fake_codex(monkeypatch, act)
    out = run(repo, write_tests=False)
    p = prompts[-1]
    assert "+SMALL_CHANGE" in p, "file lớn không được chiếm chỗ của file nhỏ"
    listed = p.split("## INCOMPLETE DIFF")[1]
    assert "- backend/app.py" in listed and "- huge_new.txt" in listed and "root.py" not in listed
    assert len(p) < team.REVIEW_DIFF_CHARS + 5000
    review = out["rounds"][0]["review"]
    assert review["diff_omitted"] == ["backend/app.py", "huge_new.txt"] and review["diff_omitted_count"] == 2


def test_review_diff_skips_junk_binary_content_and_symlink_target(repo, tmp_path_factory):
    (repo / "logo.png").write_bytes(b"\x89PNG\0\0secret-bytes")
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__" / "a.pyc").write_bytes(b"x")
    outside = tmp_path_factory.mktemp("outside") / "id_rsa"
    outside.write_text("PRIVATE KEY")
    try:
        (repo / "link.txt").symlink_to(outside)
    except OSError:
        pass  # Windows không có quyền tạo symlink: vẫn kiểm tra phần còn lại
    d = asyncio.run(review_diff(repo, 20000))
    assert "logo.png" in d["diff"] and "secret-bytes" not in d["diff"]
    assert "pyc" not in d["diff"] and "PRIVATE KEY" not in d["diff"]
    assert d["omitted"] == []
