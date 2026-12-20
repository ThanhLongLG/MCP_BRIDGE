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
