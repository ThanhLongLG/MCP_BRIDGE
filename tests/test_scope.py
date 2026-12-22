"""allowed_paths: agent chỉ được sửa trong phạm vi của việc. Dùng Codex/agy giả, không tốn hạn mức."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import git, parallel, scope, team, tools
from codex_bridge.parallel import ParallelTask
from codex_bridge.process import TIMEOUT_CODE, TIMEOUT_MSG
from codex_bridge.roles import RoleSetting

PASS = f"{Path(sys.executable).as_posix()} -c pass"


def _git(d: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=d, check=True, capture_output=True, encoding="utf-8").stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "app"
    for name in ("src/pay/pay.py", "src/auth/auth.py", "README.md"):
        (r / name).parent.mkdir(parents=True, exist_ok=True)
        (r / name).write_text("v0\n")
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "init")
    return r


def _codex(monkeypatch, *edits: list[str]) -> list[str]:
    """Lượt thứ i ghi các file trong edits[i] (tên bắt đầu bằng '-' là xoá). Trả về các prompt đã nhận."""
    prompts: list[str] = []

    async def fake(prompt, cwd, *a, **k):
        files = edits[len(prompts)] if len(prompts) < len(edits) else []
        prompts.append(prompt)
        for name in files:
            if name.startswith("-"):
                os.remove(cwd / name[1:])
            else:
                (cwd / name).parent.mkdir(parents=True, exist_ok=True)
                (cwd / name).write_text(f"edit {len(prompts)}\n")
        report = "VERDICT: APPROVE" if prompt.startswith("You are the REVIEWER") else "## Done\n- ok"
        return {"exit_code": 0, "session_id": "s", "codex_report": report, "errors": [], "stderr_tail": ""}

    for mod in (team, tools, parallel):
        monkeypatch.setattr(mod, "codex_exec", fake)
    return prompts


def _team(repo, **kw) -> dict:
    return asyncio.run(team.run_team("g", "p", repo, PASS, **kw))


# --- quy tắc phạm vi ------------------------------------------------------------------------------


def test_normalize_and_matching():
    allowed = scope.normalize(["src\\pay\\", "./README.md", "src/pay"])
    assert allowed == ["src/pay", "README.md"]
    files = ["src/pay/a.py", "README.md", "src/payments/a.py", "src/auth/a.py", "README.md.bak"]
    assert scope.outside(allowed, files) == ["src/payments/a.py", "src/auth/a.py", "README.md.bak"]
    assert scope.outside(scope.normalize(["."]), files) == []
    assert scope.normalize(None) == [] and scope.rule([]) == ""


@pytest.mark.parametrize("bad", ["", "  ", "/etc", "C:\\Windows", "D:x", "../other", "src/../../x", "src/*.py"])
def test_bad_allowed_paths_are_rejected_before_any_call(repo, monkeypatch, bad):
    prompts = _codex(monkeypatch)
    with pytest.raises(ValueError, match="allowed_paths"):
        asyncio.run(tools.codex_run_plan("p", str(repo), allowed_paths=[bad]))
    with pytest.raises(ValueError, match="allowed_paths"):
        asyncio.run(parallel.run_parallel(repo, [ParallelTask(name="x", plan="p", allowed_paths=[bad])]))
    assert prompts == [] and "codex/" not in _git(repo, "branch")


def test_needs_a_git_repo(tmp_path, monkeypatch):
    prompts = _codex(monkeypatch)
    with pytest.raises(ValueError, match="git"):
        asyncio.run(tools.codex_run_plan("p", str(tmp_path), allowed_paths=["src"]))
    assert prompts == []


# --- codex_run_plan / codex_followup ----------------------------------------------------------------


def test_run_plan_reports_edits_new_files_and_deletions_outside(repo, monkeypatch):
    (repo / "README.md").write_text("người dùng đang sửa dở\n", encoding="utf-8")  # có từ trước: không tính cho Codex
    prompts = _codex(monkeypatch, ["src/pay/pay.py", "new.txt", "-src/auth/auth.py"], ["README.md"], ["src/pay/pay.py"])
    out = asyncio.run(tools.codex_run_plan("do it", str(repo), allowed_paths=["src/pay"]))
    assert out["outside_files"] == ["new.txt", "src/auth/auth.py"] and out["codex_report"]
    assert "## Scope limit" in prompts[0] and "- src/pay\n" in prompts[0]
    assert (repo / "new.txt").exists(), "không tự hoàn tác"

    # File đã sửa dở từ trước mà Codex sửa tiếp thì vẫn bị phát hiện.
    out = asyncio.run(tools.codex_followup("s", "fix", str(repo), allowed_paths=["src/pay"]))
    assert out["outside_files"] == ["README.md"] and "## Scope limit" in prompts[1]
    out = asyncio.run(tools.codex_followup("s", "fix", str(repo), allowed_paths=["src/pay"]))
    assert "outside_files" not in out


def test_without_allowed_paths_nothing_changes(repo, monkeypatch):
    prompts = _codex(monkeypatch, ["README.md"])
    out = asyncio.run(tools.codex_run_plan("do it", str(repo)))
    assert "outside_files" not in out and "Scope limit" not in prompts[0]


def test_report_is_kept_when_the_check_itself_fails(repo, monkeypatch):
    _codex(monkeypatch, ["README.md"])
    real, calls = git.run, []

    async def flaky(cmd, cwd, **kw):
        if "--name-only" in cmd:
            calls.append(cmd)
            if len(calls) > 2:  # hai lần đầu là ảnh chụp trước khi chạy (viz + scope)
                return TIMEOUT_CODE, "", TIMEOUT_MSG
        return await real(cmd, cwd, **kw)

    monkeypatch.setattr(git, "run", flaky)
    out = asyncio.run(tools.codex_run_plan("do it", str(repo), allowed_paths=["src"]))
    assert out["codex_report"].startswith("## Done") and "allowed_paths" in out["scope_error"]


# --- codex_run_team ---------------------------------------------------------------------------------


def test_team_stops_when_implementer_leaves_scope(repo, monkeypatch):
    prompts = _codex(monkeypatch, ["src/pay/pay.py", "src/auth/auth.py"])
    out = _team(repo, allowed_paths=["src/pay"])
    assert out["status"] == "outside_allowed_paths" and out["outside_files"] == ["src/auth/auth.py"]
    assert len(prompts) == 1 and out["sessions"]["implementer"] == "s"  # còn phiên để nhờ Codex trả lại


def test_team_tester_may_add_tests_outside_but_not_source(repo, monkeypatch):
    prompts = _codex(monkeypatch, ["src/pay/pay.py"], ["tests/test_pay.py"])
    assert _team(repo, allowed_paths=["src/pay"])["status"] == "passed"
    assert all("## Scope limit" in p for p in prompts)  # reviewer cũng biết phạm vi

    _codex(monkeypatch, ["src/pay/pay.py"], ["tests/test_pay.py", "src/auth/auth.py"])
    out = _team(repo, allowed_paths=["src/pay"])
    assert out["status"] == "outside_allowed_paths" and out["outside_files"] == ["src/auth/auth.py"]


def test_team_checks_agy_and_its_codex_fallback(repo, monkeypatch):
    prompts = _codex(monkeypatch, ["src/pay/pay.py"])

    async def agy(prompt, cwd, *a, **k):  # sửa ra ngoài rồi mới lỗi: Codex làm thay nhưng vẫn phải báo
        (cwd / "README.md").write_text("agy\n")
        return {"exit_code": 1, "session_id": None, "codex_report": "", "errors": ["quota"], "stderr_tail": ""}

    monkeypatch.setattr(team, "agy_exec", agy)
    out = _team(repo, allowed_paths=["src/pay"], role_settings={"implementer": RoleSetting(engine="agy")})
    assert len(prompts) == 1 and out["status"] == "outside_allowed_paths" and out["outside_files"] == ["README.md"]


# --- codex_run_parallel -----------------------------------------------------------------------------


def test_parallel_tasks_have_their_own_scope(repo, monkeypatch):
    async def fake(prompt, cwd, *a, **k):
        for name in ("src/pay/pay.py", "src/auth/auth.py"):  # cả hai việc đều sửa cả hai chỗ
            (cwd / name).write_text("x\n")
        return {"exit_code": 0, "session_id": "s", "codex_report": "## Done\n- ok", "errors": [], "stderr_tail": ""}

    for mod in (team, parallel):
        monkeypatch.setattr(mod, "codex_exec", fake)
    out = asyncio.run(parallel.run_parallel(repo, [
        ParallelTask(name="pay", plan="p", allowed_paths=["src/pay"]),
        ParallelTask(name="auth", plan="p", allowed_paths=["src/auth"], verify_cmd=PASS),
        ParallelTask(name="free", plan="p"),
    ]))
    assert [(t["status"], t.get("outside_files")) for t in out["tasks"]] == [
        ("outside_allowed_paths", ["src/auth/auth.py"]),
        ("outside_allowed_paths", ["src/pay/pay.py"]),
        ("done", None),
    ]
    assert not any("allowed_paths" in w for w in out["warnings"])


def test_parallel_warns_when_scopes_overlap(repo, monkeypatch):
    _codex(monkeypatch)
    out = asyncio.run(parallel.run_parallel(repo, [
        ParallelTask(name="a", plan="p", allowed_paths=["src"]),
        ParallelTask(name="b", plan="p", allowed_paths=["src/pay"]),
    ]))
    assert any("trùng nhau" in w for w in out["warnings"])
