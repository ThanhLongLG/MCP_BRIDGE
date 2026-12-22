"""Lỗi của git, file bị khoá, output lạ hay quá nhiều file không được làm mất báo cáo hoặc bị nuốt im lặng.

Dùng Codex giả, không tốn hạn mức.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import agy, codex, git, parallel, team, tools, verify, viz, worktree
from codex_bridge.config import FILES_MAX
from codex_bridge.parallel import ParallelTask
from codex_bridge.process import TIMEOUT_CODE, TIMEOUT_MSG
from codex_bridge.roles import RoleSetting

PASS = f"{Path(sys.executable).as_posix()} -c pass"


def _git(d: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=d, check=True, capture_output=True, encoding="utf-8").stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "app"
    r.mkdir()
    (r / "a.py").write_text("a\n")
    (r / "b.py").write_text("b\n")
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "init")
    return r


def _res(report="## Done\n- ok", code=0) -> dict:
    return {"exit_code": code, "session_id": "s", "codex_report": report, "errors": [], "stderr_tail": ""}


def _codex(monkeypatch, act=lambda cwd: None) -> list[str]:
    calls: list[str] = []

    async def fake(prompt, cwd, *a, **k):
        calls.append("codex")
        act(cwd)
        return _res()

    for mod in (team, tools, parallel):
        monkeypatch.setattr(mod, "codex_exec", fake)
    return calls


def _break_git(monkeypatch, word: str) -> None:
    """Mọi lệnh git có tham số `word` đều quá giờ."""
    real = git.run

    async def run(cmd, cwd, **kw):
        if word in cmd:
            return TIMEOUT_CODE, "", TIMEOUT_MSG
        return await real(cmd, cwd, **kw)

    monkeypatch.setattr(git, "run", run)


# --- git lỗi ------------------------------------------------------------------------------------


def test_git_failure_is_not_reported_as_no_changes(repo, monkeypatch):
    (repo / "a.py").write_text("changed\n")
    _break_git(monkeypatch, "--name-only")
    with pytest.raises(git.GitError, match="quá giờ"):
        asyncio.run(git.changed_paths(repo))
    with pytest.raises(git.GitError):
        asyncio.run(worktree.commit_all(repo, "m"))


def test_run_plan_keeps_report_when_git_fails_afterwards(repo, monkeypatch):
    _codex(monkeypatch)
    _break_git(monkeypatch, "--porcelain")
    out = asyncio.run(tools.codex_run_plan("do it", str(repo)))
    assert out["codex_report"].startswith("## Done") and "quá giờ" in out["git_error"]
    assert "changed_files" not in out


def test_run_team_keeps_steps_when_something_breaks_after_an_agent_ran(repo, monkeypatch):
    _codex(monkeypatch, lambda cwd: (cwd / "a.py").write_text("x\n"))

    async def boom(cwd):
        raise OSError("đĩa lỗi")

    monkeypatch.setattr(team, "fingerprint", boom)
    out = asyncio.run(team.run_team("g", "p", repo, PASS, write_tests=False, review=False))
    assert out["status"] == "error" and "đĩa lỗi" in out["error"]
    assert out["steps"][0]["report"].startswith("## Done") and out["changed_files"] == [" M a.py"]


# --- file bị khoá --------------------------------------------------------------------------------


def test_unreadable_file_does_not_crash_the_run(repo, monkeypatch):
    real = Path.read_bytes

    def locked(self):
        if self.name == "db.lock":
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", locked)
    _codex(monkeypatch, lambda cwd: (cwd / "db.lock").write_text("x"))
    out = asyncio.run(team.run_team("g", "p", repo, PASS, write_tests=False, review=False))
    assert out["status"] == "passed"
    first = git.file_hashes(repo, ["db.lock"])
    (repo / "db.lock").write_text("longer")
    assert git.file_hashes(repo, ["db.lock"]) != first, "vẫn nhận ra file khoá đã đổi"
    assert "could not be read" in asyncio.run(git.review_diff(repo, 5000))["diff"]


# --- nhiều file ----------------------------------------------------------------------------------


def test_thousands_of_files_are_committed_but_lists_are_capped(repo, monkeypatch):
    def act(cwd):
        for i in range(1500):  # tên dài: vượt 32.767 ký tự dòng lệnh của Windows
            (cwd / f"generated_file_number_{i:05d}.txt").write_text("x\n")

    act(repo)
    summary = asyncio.run(git.git_summary(repo))
    review = asyncio.run(tools.codex_review_changes(str(repo)))
    assert len(summary["changed_files"]) == FILES_MAX and summary["changed_files_total"] == 1500
    assert len(review["untracked_files"]) == FILES_MAX and review["untracked_files_total"] == 1500
    _git(repo, "clean", "-qfd")

    _codex(monkeypatch, act)
    out = asyncio.run(parallel.run_parallel(repo, [ParallelTask(name="gen", plan="p")]))
    t = out["tasks"][0]
    assert t["status"] == "done" and t["commit"] and "error" not in t
    assert len(t["files"]) == FILES_MAX and t["files_total"] == 1500
    branch = asyncio.run(tools.codex_review_branch(str(repo), "codex/gen"))
    assert branch["files_total"] == 1500 and branch["diff"] is None
    assert "1500 files changed" in branch["diff_stat"], "dòng tổng vẫn đủ"
    assert len(json.dumps([out, branch])) < 40_000
    assert _git(Path(t["worktree"]), "status", "--porcelain") == ""
    page = (repo / ".codex-bridge" / "plan.js").read_text(encoding="utf-8")
    assert page.count('"file": "generated_file') <= viz.FILES_SHOWN + viz.ACTIVITY_MAX and "file khác" in page


def test_commit_all_handles_odd_names_and_staged_deletions(repo):
    (repo / "[id].tsx").write_text("route\n")
    (repo / "i.tsx").write_text("other\n")
    (repo / "có dấu cách.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "rm", "-q", "b.py")  # không còn trong index lẫn đĩa
    os.remove(repo / "a.py")
    assert asyncio.run(worktree.commit_all(repo, "m"))
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "-c", "core.quotepath=off", "ls-files").splitlines() == ["[id].tsx", "có dấu cách.txt", "i.tsx"]


def test_commit_all_reports_a_failed_add(repo):
    (repo / "a.py").write_text("x\n")
    (repo / ".git" / "index.lock").write_text("")
    with pytest.raises(RuntimeError, match="git add"):
        asyncio.run(worktree.commit_all(repo, "m"))


# --- ngân sách, verify_cmd, output lạ -------------------------------------------------------------


def test_agy_fallback_respects_the_call_budget(repo, monkeypatch):
    calls = _codex(monkeypatch)

    async def broken_agy(*a, **k):
        calls.append("agy")
        return {**_res("", 1), "errors": ["quota"], "engine": "agy"}

    monkeypatch.setattr(team, "agy_exec", broken_agy)
    out = asyncio.run(team.run_team("g", "p", repo, PASS, max_codex_calls=1,
                                    role_settings={"implementer": RoleSetting(engine="agy")}))
    assert calls == ["agy"] and out["status"] == "codex_budget_exhausted"


@pytest.mark.parametrize("cmd", ["npm test & calc", "npm test && calc", 'npm test -- "a|b"', "npm test > out.txt", "npm test %PATH%"])
def test_cmd_metacharacters_are_rejected_for_batch_files(cmd, monkeypatch):
    monkeypatch.setattr(verify.shutil, "which", lambda p: rf"C:\nodejs\{p}.CMD")
    with pytest.raises(ValueError, match="cmd.exe"):
        verify.parse_cmd(cmd)


def test_plain_arguments_still_work_for_batch_and_exe(monkeypatch):
    monkeypatch.setattr(verify.shutil, "which", lambda p: rf"C:\nodejs\{p}.CMD")
    assert verify.parse_cmd("npm run test:unit -- --grep=login")[1:] == ["run", "test:unit", "--", "--grep=login"]
    monkeypatch.setattr(verify.shutil, "which", lambda p: rf"C:\py\{p}.exe")
    assert verify.parse_cmd('python -c "print(1 | 2)"')[-1] == "print(1 | 2)"  # .exe không qua cmd.exe


def test_unexpected_agent_output_does_not_crash(tmp_path, monkeypatch):
    assert codex.parse_jsonl('{"type":"error","error":"quota"}')[1] == ["quota"]
    assert codex.parse_jsonl('{"type":"turn.failed","error":{"message":"m"}}')[1] == ["m"]
    assert codex.parse_jsonl('{"type":"error"}')[1] == []

    async def null_response(*a, **k):
        return 0, '{"event":"result","result":{"status":"SUCCESS","response":null}}', ""

    monkeypatch.setattr(agy, "run", null_response)
    res = asyncio.run(agy.agy_exec("p", tmp_path, None, 10))
    assert res["exit_code"] != 0 and isinstance(res["codex_report"], str)


def test_history_survives_a_non_utf8_log(tmp_path):
    d = tmp_path / ".codex-bridge"
    d.mkdir()
    (d / "20260101-000000-plan.md").write_bytes(b"ok \xff\xfe")
    assert asyncio.run(tools.codex_history(str(tmp_path)))[0]["preview"].startswith("ok ")
