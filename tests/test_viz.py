"""Test ghi file Codex sửa vào plan.js cho trang plan-view. Codex giả, không tốn hạn mức."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from codex_bridge import parallel, team, tools, viz
from codex_bridge.parallel import ParallelTask

PY = Path(sys.executable).as_posix()

REPORT = (
    "## Done\n- ok\n"
    "## Files changed\n"
    "- `a.py`: đổi x thành 2\n"
    "- D:/somewhere/new.py: thêm file mới\n"
    "## Verification\n- none\n"
)


def _git(d: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=d, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "app"
    r.mkdir()
    (r / "a.py").write_text("x = 1\n")
    (r / "b.py").write_text("y = 1\n")
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    _git(r, "config", "core.autocrlf", "false")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "init")
    return r


def _plan(root: Path) -> dict:
    text = (root / ".codex-bridge" / "plan.js").read_text(encoding="utf-8")
    return json.loads(text.split("=", 1)[1].strip().rstrip(";"))


def _edits(plan: dict) -> dict[str, dict]:
    found = list(plan.get("edits", []))
    for s in plan.get("steps", []):
        found += s.get("edits", [])
    return {e["file"]: e for e in found}


async def fake_writer(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None):
    (Path(cwd) / "a.py").write_text("x = 2\n")
    (Path(cwd) / "new.py").write_text("print('hi')\n")
    return {"exit_code": 0, "session_id": "s", "codex_report": REPORT, "errors": [], "stderr_tail": ""}


def test_files_changed_parses_report_variants():
    report = "## Done\n- a: b\n## Files changed\n- `x/y.py`: one\n* .\\z.py — two\n- w.py - three\nnot a bullet\n## Problems\n- p: q"
    assert viz.files_changed(report) == {"x/y.py": "one", "z.py": "two", "w.py": "three"}
    assert viz.files_changed("no sections") == {}


def test_run_plan_records_only_files_codex_changed(repo, monkeypatch):
    (repo / "b.py").write_text("y = 99\n")  # Claude sửa trước khi giao Codex: không được tính cho Codex
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    out = asyncio.run(tools.codex_run_plan("do it", str(repo)))

    page = Path(out["plan_view"])
    assert page.name == "plan-view.html" and page.read_bytes() == viz.TEMPLATE.read_bytes()
    assert (repo / ".codex-bridge" / ".gitignore").is_file()
    edits = _edits(_plan(repo))
    assert set(edits) == {"a.py", "new.py"}
    a, new = edits["a.py"], edits["new.py"]
    assert (a["by"], a["label"], a["why"], a["plus"], a["minus"]) == ("codex", "run_plan", "đổi x thành 2", 1, 1)
    assert "+x = 2" in a["diff"]
    assert new["new"] and new["why"] == "thêm file mới" and "+print('hi')" in new["diff"]


def test_attaches_to_doing_step_and_keeps_user_plan(repo, monkeypatch):
    d = repo / ".codex-bridge"
    d.mkdir()
    (d / "plan.js").write_text('window.PLAN = {"title": "T", "steps": [{"text": "s1", "status": "doing"}]};')
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    asyncio.run(tools.codex_run_plan("do it", str(repo)))

    plan = _plan(repo)
    assert plan["title"] == "T" and "edits" not in plan
    assert {e["file"] for e in plan["steps"][0]["edits"]} == {"a.py", "new.py"}
    assert plan["activity"][0]["tool"].startswith("Codex")


def test_read_only_and_non_git_record_nothing(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    out = asyncio.run(tools.codex_run_plan("look", str(repo), sandbox="read-only"))
    assert "plan_view" not in out and not (repo / ".codex-bridge" / "plan.js").exists()

    plain = tmp_path / "plain"
    plain.mkdir()
    out = asyncio.run(tools.codex_run_plan("do it", str(plain)))
    assert "plan_view" not in out


def test_broken_plan_file_is_left_alone_and_tool_still_works(repo, monkeypatch):
    d = repo / ".codex-bridge"
    d.mkdir()
    (d / "plan.js").write_text("window.PLAN = {broken")
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    out = asyncio.run(tools.codex_run_plan("do it", str(repo)))
    assert out["exit_code"] == 0 and "plan_view" not in out
    assert (d / "plan.js").read_text() == "window.PLAN = {broken"


def _old_plan(repo: Path, steps: list) -> Path:
    d = repo / ".codex-bridge"
    d.mkdir()
    p = d / "plan.js"
    p.write_text("window.PLAN = " + json.dumps({"title": "cũ", "steps": steps}) + ";")
    past = time.time() - 3600  # trước commit mới nhất
    os.utime(p, (past, past))
    return p


def test_finished_plan_older_than_head_is_archived(repo, monkeypatch):
    _old_plan(repo, [{"text": "s", "status": "done"}])
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    asyncio.run(tools.codex_run_plan("do it", str(repo)))

    archived = list((repo / ".codex-bridge").glob("*-plan.js"))
    assert len(archived) == 1 and archived[0].name[:8].isdigit()
    assert viz._load(archived[0])["title"] == "cũ"
    plan = _plan(repo)
    assert plan["title"] != "cũ" and {e["file"] for e in plan["edits"]} == {"a.py", "new.py"}


def test_plan_with_doing_step_is_never_archived(repo, monkeypatch):
    _old_plan(repo, [{"text": "s", "status": "doing"}])
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    asyncio.run(tools.codex_run_plan("do it", str(repo)))
    assert not list((repo / ".codex-bridge").glob("*-plan.js"))
    assert _plan(repo)["title"] == "cũ"


def test_oversized_plan_drops_oldest_diffs_first(monkeypatch):
    monkeypatch.setattr(viz, "SIZE_MAX", 6000)
    old = [{"file": f"f{i}.py", "at": f"2026-01-0{i + 1}", "diff": "+" + "x" * 2000} for i in range(4)]
    plan = {"steps": [{"text": "s", "edits": old[:2]}], "edits": old[2:]}
    text = viz._dump(plan)
    assert len(text) <= 6000
    kept = {e["file"]: e for e in viz._edits(plan)}
    assert kept["f0.py"]["dropped"] and kept["f0.py"]["diff"] == ""
    assert kept["f3.py"]["diff"] and "dropped" not in kept["f3.py"]


def test_followup_records_with_its_label(repo, monkeypatch):
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    asyncio.run(tools.codex_followup("abc-123", "fix it", str(repo)))
    assert _edits(_plan(repo))["a.py"]["label"] == "followup"


def test_team_records_writer_roles_only(repo, monkeypatch):
    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None):
        if prompt.startswith("You are the TESTER"):
            (Path(cwd) / "test_a.py").write_text("def test_a(): pass\n")
            report = "## Files changed\n- test_a.py: test cho a\n"
        elif prompt.startswith("You are the REVIEWER"):
            report = "## Issues\n- none\nVERDICT: APPROVE"
        else:
            (Path(cwd) / "a.py").write_text("x = 3\n")
            report = "## Files changed\n- a.py: x = 3\n"
        return {"exit_code": 0, "session_id": "s", "codex_report": report, "errors": [], "stderr_tail": ""}

    monkeypatch.setattr(team, "codex_exec", fake)
    out = asyncio.run(team.run_team("g", "p", repo, f"{PY} -c pass"))
    assert out["status"] == "passed" and out["plan_view"]
    edits = _edits(_plan(repo))
    assert (edits["a.py"]["label"], edits["a.py"]["why"]) == ("implementer", "x = 3")
    assert (edits["test_a.py"]["label"], edits["test_a.py"]["why"]) == ("tester", "test cho a")


def test_parallel_records_into_main_repo_before_commit(repo, monkeypatch):
    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None):
        (Path(cwd) / "c.py").write_text("z = 1\n")
        return {"exit_code": 0, "session_id": "s", "codex_report": "## Files changed\n- c.py: thêm c\n",
                "errors": [], "stderr_tail": ""}

    monkeypatch.setattr(parallel, "codex_exec", fake)
    out = asyncio.run(parallel.run_parallel(repo, [ParallelTask(name="viec-c", plan="p")]))
    try:
        assert out["tasks"][0]["commit"] and out["plan_view"]
        e = _edits(_plan(repo))["c.py"]
        assert (e["label"], e["why"], e["plus"]) == ("việc viec-c", "thêm c", 1)
        assert "+z = 1" in e["diff"]
    finally:
        asyncio.run(tools.codex_worktree_cleanup(str(repo), force=True))
