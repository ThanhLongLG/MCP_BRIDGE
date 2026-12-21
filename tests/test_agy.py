"""Test reviewer chạy bằng agy (Gemini) với agy giả: không gọi agy thật, không tốn hạn mức."""

from __future__ import annotations

import asyncio
import json

import pytest

from codex_bridge import agy, team
from codex_bridge.roles import RoleSetting, pick_settings
from tests.test_team import BUG, FIXED, TEST_FILE, VERIFY, FakeCodex, repo, verdict, write  # noqa: F401


def _result(status="SUCCESS", response="## Issues\n- none\nVERDICT: APPROVE", error=None):
    res = {"conversation_id": "conv-1", "status": status, "response": response}
    if error:
        res["error"] = error
    return json.dumps({"event": "init", "conversation_id": "conv-1"}) + "\n" + json.dumps({"event": "result", "result": res}) + "\n"


def test_agy_exec_is_read_only_and_parses_result(tmp_path, monkeypatch):
    seen = {}

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60):
        seen["cmd"], seen["stdin"] = cmd, stdin_text
        return 0, _result(), ""

    monkeypatch.setattr(agy, "run", fake_run)
    monkeypatch.setattr(agy, "AGY_MODEL", None)
    res = asyncio.run(agy.agy_exec("review this: đ", tmp_path, "gemini-x", 60, effort="low"))
    cmd = seen["cmd"]
    assert "--mode=plan" in cmd and "--sandbox" in cmd and cmd[-1] == "-p="
    assert not any("dangerously" in c for c in cmd)
    assert "--model=gemini-x" in cmd and "--effort=low" in cmd
    msg = json.loads(seen["stdin"])
    assert msg["event"] == "user" and msg["message"]["content"] == agy.NO_COMMANDS + "review this: đ"
    assert res["exit_code"] == 0 and res["session_id"] == "conv-1" and res["codex_report"].endswith("APPROVE")


@pytest.mark.parametrize(
    "code,stdout",
    [(0, _result(status="ERROR", response="", error="quota exceeded")), (0, _result(response="")), (1, "")],
)
def test_agy_exec_failures(tmp_path, monkeypatch, code, stdout):
    async def fake_run(cmd, cwd, stdin_text=None, timeout=60):
        return code, stdout, "boom"

    monkeypatch.setattr(agy, "run", fake_run)
    res = asyncio.run(agy.agy_exec("x", tmp_path, None, 60))
    assert res["exit_code"] != 0 and res["errors"]


def test_agy_does_not_inherit_codex_model():
    rs = {"reviewer": RoleSetting(engine="agy")}
    assert pick_settings("reviewer", rs, "gpt-codex", "high") == (None, None)
    rs = {"reviewer": RoleSetting(engine="agy", model="gemini-x", reasoning_effort="low")}
    assert pick_settings("reviewer", rs, "gpt-codex", "high") == ("gemini-x", "low")


class FakeAgy:
    """Mỗi kết quả là dict, hoặc hàm (cwd) -> dict để giả agy sửa file."""

    def __init__(self, *results):
        self.results, self.prompts, self.calls = list(results), [], []

    async def __call__(self, prompt, cwd, model, timeout, effort=None, writes=False, resume=None):
        self.prompts.append(prompt)
        self.calls.append((writes, resume))
        res = self.results.pop(0)
        return res(cwd) if callable(res) else res


def _ok(report):
    return {"exit_code": 0, "session_id": "conv", "codex_report": report, "errors": [], "stderr_tail": "", "engine": "agy"}


def _run(fake_codex, fake_agy, monkeypatch, cwd, **kw):
    monkeypatch.setattr(team, "codex_exec", fake_codex)
    monkeypatch.setattr(team, "agy_exec", fake_agy)
    return asyncio.run(team.run_team("fix cong", "1. return a + b", cwd, VERIFY, **kw))


def test_reviewer_runs_on_agy(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[TEST_FILE], reviewer=[])
    gem = FakeAgy(_ok("## Issues\n- none\nVERDICT: APPROVE"))
    out = _run(fake, gem, monkeypatch, repo, role_settings={"reviewer": RoleSetting(engine="agy")})
    assert out["status"] == "passed"
    assert [c[0] for c in fake.calls] == ["implementer", "tester"]  # Codex không làm reviewer
    assert out["codex_calls"] == 2 and out["agy_calls"] == 1
    assert out["steps"][-1]["engine"] == "agy" and gem.prompts[0].startswith("You are the REVIEWER")


def test_agy_calls_count_toward_budget(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[TEST_FILE], reviewer=[])
    gem = FakeAgy(_ok("## Issues\n- tinh.py:1 x -> y\nVERDICT: CHANGES_REQUESTED"))
    out = _run(fake, gem, monkeypatch, repo, max_codex_calls=3, role_settings={"reviewer": RoleSetting(engine="agy")})
    # 2 lượt Codex + 1 lượt agy = 3: implementer không được gọi thêm để sửa.
    assert out["status"] == "codex_budget_exhausted"
    assert out["codex_calls"] == 2 and out["agy_calls"] == 1


def test_agy_failure_falls_back_to_codex(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[TEST_FILE], reviewer=[verdict("APPROVE")])
    gem = FakeAgy({"exit_code": 1, "session_id": None, "codex_report": "", "errors": ["quota"], "stderr_tail": "x"})
    out = _run(fake, gem, monkeypatch, repo, role_settings={"reviewer": RoleSetting(engine="agy")})
    assert out["status"] == "passed"
    assert [c[0] for c in fake.calls] == ["implementer", "tester", "reviewer"]
    agy_step = next(s for s in out["steps"] if s.get("engine") == "agy")
    assert agy_step["fallback"] and out["rounds"][0]["review"]["approved"] is True


def test_agy_not_allowed_for_tester(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[], tester=[], reviewer=[])
    with pytest.raises(ValueError, match="agy"):
        _run(fake, FakeAgy(), monkeypatch, repo, role_settings={"tester": RoleSetting(engine="agy")})
    assert fake.calls == []


def test_agy_exec_implementer_edits_and_resumes(tmp_path, monkeypatch):
    seen = {}

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60):
        seen["cmd"], seen["stdin"] = cmd, stdin_text
        return 0, _result(response="## Done\n- ok"), ""

    monkeypatch.setattr(agy, "run", fake_run)
    monkeypatch.setattr(agy, "AGY_MODEL", None)
    asyncio.run(agy.agy_exec("build the page", tmp_path, None, 60, writes=True, resume="conv-1"))
    cmd = seen["cmd"]
    assert "--mode=accept-edits" in cmd and "--mode=plan" not in cmd and "--sandbox" in cmd
    assert "--conversation=conv-1" in cmd and cmd[-1] == "-p="
    assert not any("dangerously" in c for c in cmd)
    assert json.loads(seen["stdin"])["message"]["content"] == agy.NO_COMMANDS_EDIT + "build the page"


def test_agy_exec_names_denied_permission(tmp_path, monkeypatch):
    # stderr thật của agy 1.6.1 khi định ghi file ngoài dự án ở chế độ accept-edits.
    err = ('jetski: no output produced — a tool required the "write_file" permission that headless mode cannot '
           "prompt for, so it was auto-denied.")

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60):
        return 0, _result(response=""), err

    monkeypatch.setattr(agy, "run", fake_run)
    res = asyncio.run(agy.agy_exec("x", tmp_path, None, 60, writes=True))
    assert res["exit_code"] != 0 and any('"write_file"' in e for e in res["errors"])


def test_edit_header_reports_deletions_in_plan_header_section():
    # agy không xoá được file: phải báo trong đúng mục câu hỏi của báo cáo để Claude tự xoá.
    from codex_bridge.config import PLAN_HEADER
    section = "## Problems / questions for the planner"
    assert section in PLAN_HEADER and section in agy.NO_COMMANDS_EDIT
    assert "cannot delete" in agy.NO_COMMANDS_EDIT


def test_agy_exec_rejects_bad_conversation_id(tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(agy.agy_exec("x", tmp_path, None, 60, writes=True, resume="--dangerously-skip-permissions"))


def _agy_writes(text):
    def act(cwd):
        (cwd / "tinh.py").write_text(text)
        return _ok("## Done\n- ok")
    return act


def test_implementer_runs_on_agy_and_resumes(repo, monkeypatch):
    from tests.test_team import WRONG
    fake = FakeCodex(repo, implementer=[], tester=[TEST_FILE], reviewer=[verdict("APPROVE")])
    gem = FakeAgy(_agy_writes(WRONG), _agy_writes(FIXED))
    out = _run(fake, gem, monkeypatch, repo, role_settings={"implementer": RoleSetting(engine="agy")})
    assert out["status"] == "passed"
    assert [c[0] for c in fake.calls] == ["tester", "reviewer"]  # Codex không làm implementer
    assert gem.calls == [(True, None), (True, "conv")]  # lượt sửa nối phiên agy
    assert gem.prompts[1].startswith("The planner ran checks")
    assert out["agy_calls"] == 2 and out["sessions"]["implementer"] == "conv"
    assert (repo / "tinh.py").read_text() == FIXED


def test_implementer_agy_failure_mid_run_switches_to_fresh_codex(repo, monkeypatch):
    from tests.test_team import WRONG
    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[TEST_FILE], reviewer=[verdict("APPROVE")])
    fail = {"exit_code": 1, "session_id": None, "codex_report": "", "errors": ["quota"], "stderr_tail": "x"}
    gem = FakeAgy(_agy_writes(WRONG), fail)
    prompts = []

    async def spy(prompt, *a, **kw):
        prompts.append(prompt)
        return await fake(prompt, *a, **kw)

    out = _run(spy, gem, monkeypatch, repo, role_settings={"implementer": RoleSetting(engine="agy")})
    assert "## Goal\nfix cong" in prompts[1] and "The planner ran checks" in prompts[1]
    assert out["status"] == "passed"
    # Codex không nối được phiên agy: implementer chạy phiên mới (resume=None).
    assert fake.calls[1] == ("implementer", "workspace-write", None)
    assert out["sessions"]["implementer"] == "implementer-session"
    assert any(s.get("fallback") for s in out["steps"] if s.get("engine") == "agy")
