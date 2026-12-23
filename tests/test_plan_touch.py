import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "plan_touch.py"
spec = importlib.util.spec_from_file_location("plan_touch", SCRIPT)
plan_touch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan_touch)


def _plan(root: Path, data: dict) -> Path:
    d = root / ".codex-bridge"
    d.mkdir()
    p = d / "plan.js"
    p.write_text("window.PLAN = " + json.dumps(data) + ";\n", encoding="utf-8")
    return p


def _event(path: Path, tool: str = "Edit") -> dict:
    return {"tool_name": tool, "tool_input": {"file_path": str(path)}}


def test_records_file_newest_first_without_duplicates(tmp_path):
    p = _plan(tmp_path, {"title": "x", "steps": []})
    a, b = tmp_path / "pkg" / "a.py", tmp_path / "b.py"
    assert plan_touch.record(_event(a), tmp_path, "2026-01-01 10:00:00")
    assert plan_touch.record(_event(b, "Write"), tmp_path, "2026-01-01 10:01:00")
    assert plan_touch.record(_event(a), tmp_path, "2026-01-01 10:02:00")

    plan = plan_touch.load(p)
    assert plan["touched"] == ["pkg/a.py", "b.py"]
    assert [x["file"] for x in plan["activity"]] == ["pkg/a.py", "b.py", "pkg/a.py"]
    assert plan["activity"][1]["tool"] == "Write"
    assert plan["updated"] == "2026-01-01 10:02:00"
    assert plan["title"] == "x"


def test_activity_is_capped(tmp_path):
    p = _plan(tmp_path, {})
    for i in range(plan_touch.ACTIVITY_MAX + 5):
        plan_touch.record(_event(tmp_path / f"f{i}.py"), tmp_path, "t")
    assert len(plan_touch.load(p)["activity"]) == plan_touch.ACTIVITY_MAX


def test_ignores_outside_project_and_own_folder(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    p = _plan(root, {})
    before = p.read_text(encoding="utf-8")
    assert not plan_touch.record(_event(tmp_path / "other.py"), root, "t")
    assert not plan_touch.record(_event(root / ".codex-bridge" / "plan.js"), root, "t")
    assert not plan_touch.record({"tool_name": "Edit", "tool_input": {}}, root, "t")
    assert p.read_text(encoding="utf-8") == before


def test_no_plan_file_does_nothing(tmp_path):
    assert not plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")
    assert not (tmp_path / ".codex-bridge").exists()


def test_main_never_fails_on_bad_input(monkeypatch, tmp_path):
    import io
    import sys

    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"not json")))
    assert plan_touch.main() == 0


# --- diff gắn vào bước (cần repo git thật) ---

import subprocess


def _repo(root: Path) -> None:
    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("config", "core.autocrlf", "false")
    (root / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    git("add", "a.py")
    git("commit", "-q", "-m", "init")


def _doing_plan(root: Path) -> Path:
    return _plan(root, {"steps": [
        {"text": "xong rồi", "status": "done"},
        {"text": "đang làm", "status": "doing"},
    ]})


def test_diff_of_tracked_file_goes_to_doing_step(tmp_path):
    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    (tmp_path / "a.py").write_text("one\nTWO\nthree\n", encoding="utf-8")
    plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "2026-01-01 10:00:00")

    plan = plan_touch.load(p)
    assert "edits" not in plan["steps"][0]
    (e,) = plan["steps"][1]["edits"]
    assert (e["file"], e["by"], e["plus"], e["minus"], e["new"]) == ("a.py", "claude", 2, 1, False)
    assert "+TWO" in e["diff"] and "-two" in e["diff"]


def test_untracked_file_is_all_added(tmp_path):
    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    (tmp_path / "new.py").write_text("x\ny\n", encoding="utf-8")
    plan_touch.record(_event(tmp_path / "new.py", "Write"), tmp_path, "t")

    (e,) = plan_touch.load(p)["steps"][1]["edits"]
    assert (e["new"], e["plus"], e["minus"]) == (True, 2, 0)
    assert "+x\n+y\n" in e["diff"]


def test_same_file_keeps_latest_diff_only(tmp_path):
    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    for text in ("one\n", "one\ntwo\nlast\n"):
        (tmp_path / "a.py").write_text(text, encoding="utf-8")
        plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")

    (e,) = plan_touch.load(p)["steps"][1]["edits"]
    assert (e["plus"], e["minus"]) == (1, 0)


def test_edit_without_doing_step_is_unplanned(tmp_path):
    _repo(tmp_path)
    p = _plan(tmp_path, {"steps": [{"text": "x", "status": "todo"}]})
    (tmp_path / "a.py").write_text("changed\n", encoding="utf-8")
    plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")

    plan = plan_touch.load(p)
    assert "edits" not in plan["steps"][0]
    assert [e["file"] for e in plan["edits"]] == ["a.py"]


def test_long_diff_is_truncated(tmp_path):
    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    (tmp_path / "a.py").write_text("\n".join(f"line {i} " + "y" * 80 for i in range(500)), encoding="utf-8")
    plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")

    (e,) = plan_touch.load(p)["steps"][1]["edits"]
    assert e["truncated"] and len(e["diff"]) == plan_touch.DIFF_MAX
    assert e["plus"] == 500


def test_outside_git_records_file_without_diff(tmp_path):
    p = _doing_plan(tmp_path)
    plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")
    plan = plan_touch.load(p)
    assert plan["touched"] == ["a.py"]
    assert "edits" not in plan["steps"][1]


def test_finished_old_plan_is_archived_and_not_written(tmp_path):
    import os
    import time

    _repo(tmp_path)
    p = _plan(tmp_path, {"title": "cũ", "steps": [{"text": "s", "status": "done"}]})
    past = time.time() - 3600
    os.utime(p, (past, past))
    (tmp_path / "a.py").write_text("changed\n", encoding="utf-8")

    assert not plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")
    assert not p.exists()
    (archived,) = (tmp_path / ".codex-bridge").glob("*-plan.js")
    assert archived.name[:8].isdigit() and plan_touch.load(archived)["title"] == "cũ"


def test_old_plan_with_doing_step_keeps_recording(tmp_path):
    import os
    import time

    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    past = time.time() - 3600
    os.utime(p, (past, past))
    (tmp_path / "a.py").write_text("changed\n", encoding="utf-8")
    assert plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")
    assert plan_touch.load(p)["steps"][1]["edits"][0]["file"] == "a.py"


def test_oversized_plan_drops_oldest_diffs(monkeypatch):
    monkeypatch.setattr(plan_touch, "SIZE_MAX", 6000)
    plan = {"edits": [{"file": f"f{i}.py", "at": f"2026-01-0{i + 1}", "diff": "+" + "x" * 2000} for i in range(4)]}
    assert len(plan_touch.dump(plan)) <= 6000
    assert plan["edits"][0]["dropped"] and plan["edits"][3]["diff"]


def test_stale_doing_step_sends_edit_to_unplanned(tmp_path):
    import time

    _repo(tmp_path)
    p = _plan(tmp_path, {"steps": [{"text": "cũ", "status": "doing", "files": ["a.py"], "since": time.time() - 3600}]})
    (tmp_path / "a.py").write_text("changed\n", encoding="utf-8")
    plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")
    plan = plan_touch.load(p)
    assert "edits" not in plan["steps"][0] and plan["edits"][0]["stale_step"] == "cũ"


def test_file_outside_step_list_is_flagged(tmp_path):
    _repo(tmp_path)
    p = _plan(tmp_path, {"steps": [{"text": "s", "status": "doing", "files": ["b.py"]}]})
    (tmp_path / "a.py").write_text("changed\n", encoding="utf-8")
    plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")
    (e,) = plan_touch.load(p)["steps"][0]["edits"]
    assert e["off_step"] is True


def test_script_runs_end_to_end_as_a_hook(tmp_path):
    # main() nuốt mọi lỗi: chạy như Claude Code chạy hook để bắt lỗi im lặng (vd. thiếu import).
    import os
    import subprocess
    import sys

    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    (tmp_path / "a.py").write_text("changed\n", encoding="utf-8")
    event = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": str(tmp_path / "a.py")}})
    proc = subprocess.run([sys.executable, str(SCRIPT)], input=event.encode(), capture_output=True,
                          env={**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path)}, timeout=30)
    assert proc.returncode == 0
    (e,) = plan_touch.load(p)["steps"][1]["edits"]
    assert e["file"] == "a.py" and "+changed" in e["diff"]


def test_ignored_file_is_recorded_without_content(tmp_path):
    _repo(tmp_path)
    (tmp_path / ".gitignore").write_text("secret.md\n", encoding="utf-8")
    p = _doing_plan(tmp_path)
    (tmp_path / "secret.md").write_text("private\n", encoding="utf-8")
    plan_touch.record(_event(tmp_path / "secret.md"), tmp_path, "t")

    (e,) = plan_touch.load(p)["steps"][1]["edits"]
    assert e["ignored"] and e["diff"] == "" and not e["new"]
    assert "private" not in p.read_text(encoding="utf-8")


def test_hook_writes_project_tree_once(tmp_path):
    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    (tmp_path / "a.py").write_text("changed\n", encoding="utf-8")
    plan_touch.record(_event(tmp_path / "a.py"), tmp_path, "t")
    assert plan_touch.load(p)["tree"]["dirs"].get("") >= 1


def test_writing_the_plan_adds_tree_and_page(tmp_path):
    # Kế hoạch vừa viết chưa có cây: trang phải vẽ được thư mục ngay, không đợi lần sửa code đầu tiên.
    _repo(tmp_path)
    p = _doing_plan(tmp_path)
    page = p.with_name("plan-view.html")
    page.write_text("bản cũ", encoding="utf-8")
    assert plan_touch.record(_event(p, "Write"), tmp_path, "t")

    plan = plan_touch.load(p)
    assert plan["tree"] == {"dirs": {"": 1}, "total": 1}
    assert "touched" not in plan and "edits" not in plan["steps"][1]
    assert page.read_bytes() == plan_touch.TEMPLATE.read_bytes()
    # Đã có cây thì không ghi lại file (Claude còn sửa `status` trên đó).
    before = p.read_bytes()
    assert not plan_touch.record(_event(p), tmp_path, "t")
    assert p.read_bytes() == before
