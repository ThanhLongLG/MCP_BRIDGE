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


async def fake_writer(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None, schema=None):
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


def test_read_only_and_non_git_show_progress_but_no_edits(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    out = asyncio.run(tools.codex_run_plan("look", str(repo), sandbox="read-only"))
    assert out["plan_view"] and _edits(_plan(repo)) == {}
    assert _run0(repo)["status"] == "done"

    plain = tmp_path / "plain"
    plain.mkdir()
    out = asyncio.run(tools.codex_run_plan("do it", str(plain)))
    assert out["plan_view"] and _edits(_plan(plain)) == {}


def test_run_plan_shows_running_from_the_start(repo, monkeypatch):
    seen = {}

    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None, schema=None):
        seen["page"] = (repo / ".codex-bridge" / "plan-view.html").is_file()
        seen["run"] = _run0(repo)
        return await fake_writer(prompt, cwd, sandbox, model, timeout)

    monkeypatch.setattr(tools, "codex_exec", fake)
    asyncio.run(tools.codex_run_plan("Goal: sửa giao diện Docker\nSteps: ...", str(repo)))
    assert seen["page"] and seen["run"]["status"] == "running"
    assert seen["run"]["title"] == "sửa giao diện Docker"
    assert [(e["key"], e["state"]) for e in seen["run"]["events"]] == [("codex", "running")]
    run = _run0(repo)
    assert (run["tool"], run["status"], run["codex_calls"]) == ("codex_run_plan", "done", 1)
    assert run["events"][0]["state"] == "ok" and "đổi x thành 2" in run["events"][0]["detail"]


def test_crash_mid_run_closes_the_run_as_error(repo, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("codex chết")

    monkeypatch.setattr(tools, "codex_exec", boom)
    with pytest.raises(RuntimeError):
        asyncio.run(tools.codex_run_plan("do it", str(repo)))
    run = _run0(repo)
    assert run["status"] == "error" and "codex chết" in run["error"]
    assert run["events"][0]["state"] == "warn"  # không còn "đang chạy"

    monkeypatch.setattr(team, "codex_exec", boom)
    with pytest.raises(RuntimeError):
        asyncio.run(team.run_team("g", "p", repo, f"{PY} -c pass"))
    run = _run0(repo)
    assert (run["tool"], run["status"]) == ("codex_run_team", "error")


def test_stale_doing_step_does_not_catch_new_edits(repo, monkeypatch):
    d = repo / ".codex-bridge"
    d.mkdir()
    step = {"text": "việc cũ", "status": "doing", "files": ["a.py"], "since": time.time() - 3600}
    (d / "plan.js").write_text("window.PLAN = " + json.dumps({"steps": [step]}) + ";", encoding="utf-8")
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    asyncio.run(tools.codex_run_plan("do it", str(repo)))

    plan = _plan(repo)
    assert "edits" not in plan["steps"][0]
    assert {e["file"]: e["stale_step"] for e in plan["edits"]} == {"a.py": "việc cũ", "new.py": "việc cũ"}


def test_fresh_doing_step_flags_files_outside_its_list(repo, monkeypatch):
    d = repo / ".codex-bridge"
    d.mkdir()
    (d / "plan.js").write_text('window.PLAN = {"steps": [{"text": "s", "status": "doing", "files": ["./a.py"]}]};')
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    asyncio.run(tools.codex_run_plan("do it", str(repo)))

    step = _plan(repo)["steps"][0]
    flags = {e["file"]: e.get("off_step", False) for e in step["edits"]}
    assert flags == {"a.py": False, "new.py": True} and step["since"] > 0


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
    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None, schema=None):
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


def _run0(root: Path) -> dict:
    return _plan(root)["runs"][0]


def test_team_progress_shows_rounds_verify_output_and_verdict(repo, monkeypatch):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    (repo / "check.py").write_text(
        "import sys\nok = 'x = 3' in open('a.py').read()\nprint('PASS' if ok else 'FAIL: x sai')\nsys.exit(0 if ok else 1)\n"
    )
    seen = []

    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None, schema=None):
        # Lúc Codex đang chạy, trang phải thấy đúng vai này ở trạng thái "running".
        seen.append([(e["key"], e["state"]) for e in _run0(repo)["events"] if e["state"] == "running"])
        if prompt.startswith("You are the REVIEWER"):
            report = "## Issues\n- tên biến chưa rõ\nVERDICT: APPROVE"
        else:
            (Path(cwd) / "a.py").write_text("x = 3\n" if resume_session else "x = 2\n")
            report = "## Problems / questions for the planner\n- none"
        return {"exit_code": 0, "session_id": "s", "codex_report": report, "errors": [], "stderr_tail": ""}

    monkeypatch.setattr(team, "codex_exec", fake)
    out = asyncio.run(team.run_team("đổi x", "p", repo, f"{PY} check.py", write_tests=False))
    assert out["status"] == "passed"

    run = _run0(repo)
    assert (run["tool"], run["title"], run["status"]) == ("codex_run_team", "đổi x", "passed")
    assert run["codex_calls"] == out["codex_calls"] and "elapsed_sec" in run
    ev = {e["key"]: e for e in run["events"]}
    assert [e["key"] for e in run["events"]] == ["r0-implementer", "r1-verify", "r1-implementer", "r2-verify", "r2-reviewer"]
    assert ev["r1-verify"]["state"] == "fail" and "FAIL: x sai" in ev["r1-verify"]["detail"]
    assert ev["r2-verify"]["state"] == "ok" and ev["r2-verify"]["round"] == 2
    assert (ev["r2-reviewer"]["state"], ev["r2-reviewer"]["verdict"]) == ("ok", "APPROVE")
    assert "tên biến chưa rõ" in ev["r2-reviewer"]["detail"]
    assert seen[0] == [("r0-implementer", "running")] and seen[-1] == [("r2-reviewer", "running")]


def test_run_end_clears_running_and_runs_are_capped(repo):
    for i in range(viz.RUNS_MAX + 2):
        rid = asyncio.run(viz.run_start(repo, "codex_run_team", f"việc {i}"))
    asyncio.run(viz.run_event(repo, rid, "r0-implementer", "implementer", "running"))
    asyncio.run(viz.run_end(repo, rid, "codex_budget_exhausted"))
    runs = _plan(repo)["runs"]
    assert len(runs) == viz.RUNS_MAX and runs[0]["title"] == f"việc {viz.RUNS_MAX + 1}"
    assert runs[0]["events"][0]["state"] == "warn" and runs[0]["status"] == "codex_budget_exhausted"


def test_event_survives_plan_rewritten_mid_run(repo):
    rid = asyncio.run(viz.run_start(repo, "codex_run_team", "t"))
    (repo / ".codex-bridge" / "plan.js").write_text('window.PLAN = {"title": "mới", "steps": []};', encoding="utf-8")
    asyncio.run(viz.run_event(repo, rid, "r1-verify", "test", "ok"))
    plan = _plan(repo)
    assert plan["title"] == "mới" and plan["runs"][0]["events"][0]["key"] == "r1-verify"


def test_progress_noop_without_run_id(repo):
    asyncio.run(viz.run_event(repo, None, "k", "t", "ok"))
    asyncio.run(viz.run_end(repo, None, "passed"))
    assert not (repo / ".codex-bridge" / "plan.js").exists()


def test_parallel_records_into_main_repo_before_commit(repo, monkeypatch):
    async def fake(prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None, schema=None):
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
        run = _run0(repo)
        assert (run["tool"], run["status"], run["codex_calls"]) == ("codex_run_parallel", "done", 1)
        (task,) = run["events"]
        assert (task["key"], task["state"], task["status"]) == ("task-viec-c", "ok", "done")
        assert task["branch"] == out["tasks"][0]["branch"]
    finally:
        asyncio.run(tools.codex_worktree_cleanup(str(repo), force=True))


def test_tree_of_counts_files_per_folder_up_to_three_levels():
    paths = ["README.md", "src/a.py", "src/b.py", "src/ui/v.cs", "src/ui/deep/x/y/z.cs", "docs\\g.md"]
    assert viz.tree_of(paths) == {
        "dirs": {"": 1, "docs": 1, "src": 2, "src/ui": 1, "src/ui/deep": 1}, "total": 6}


def test_tree_of_falls_back_to_two_levels_when_too_many_folders():
    paths = [f"a/b{i}/c{i}/f.py" for i in range(viz.TREE_MAX_DIRS + 1)]
    tree = viz.tree_of(paths)
    assert len(tree["dirs"]) == viz.TREE_MAX_DIRS + 1 and "a/b0" in tree["dirs"] and "a/b0/c0" not in tree["dirs"]


def test_run_writes_real_project_tree(repo, monkeypatch):
    monkeypatch.setattr(tools, "codex_exec", fake_writer)
    asyncio.run(tools.codex_run_plan("do it", str(repo)))
    tree = _plan(repo)["tree"]
    assert tree["total"] >= 1 and "" in tree["dirs"]
