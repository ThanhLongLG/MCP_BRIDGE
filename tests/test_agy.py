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
    def __init__(self, *results):
        self.results, self.prompts = list(results), []

    async def __call__(self, prompt, cwd, model, timeout, effort=None):
        self.prompts.append(prompt)
        return self.results.pop(0)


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


def test_agy_only_allowed_for_reviewer(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[], tester=[], reviewer=[])
    with pytest.raises(ValueError, match="agy"):
        _run(fake, FakeAgy(), monkeypatch, repo, role_settings={"implementer": RoleSetting(engine="agy")})
    assert fake.calls == []
