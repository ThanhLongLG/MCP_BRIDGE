"""Số token của từng lượt Codex. Dùng Codex giả, không tốn hạn mức."""

from __future__ import annotations

import asyncio
import json

import pytest

from codex_bridge import codex, parallel, team, tools
from codex_bridge.codex import parse_usage, sum_usage, usage_since
from codex_bridge.parallel import ParallelTask
from tests.test_live import _plan
from tests.test_team import FIXED, TEST_FILE, WRONG, FakeCodex, repo, run, verdict, write  # noqa: F401


def u(i: int, c: int = 0, o: int = 0) -> dict:
    return {"input_tokens": i, "cached_input_tokens": c, "output_tokens": o}


def _done(**usage) -> str:
    # Đúng dạng dòng mà Codex CLI 0.179.0 in ra.
    return json.dumps({"type": "turn.completed", "usage": {
        "input_tokens": 1, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 1,
        "reasoning_output_tokens": 0, **usage}})


def test_parse_usage_takes_the_last_turn():
    out = "\n".join(['{"type":"turn.started"}', _done(input_tokens=5), _done(input_tokens=100, cached_input_tokens=40, output_tokens=10)])
    assert parse_usage(out) == u(100, 40, 10)


@pytest.mark.parametrize("line", [
    "", '{"type":"turn.completed"}', '{"type":"turn.completed","usage":null}', '{"type":"turn.completed","usage":{"input_tokens":1}}',
    _done(input_tokens="5"), _done(output_tokens=-1), _done(output_tokens=True), '["turn.completed"]', '{"turn.completed"',
    '{"type":"item.completed","item":{"text":"\\"turn.completed\\""}}',
])
def test_unknown_formats_give_no_usage(line):
    assert parse_usage(line) is None


def test_usage_since_and_sum():
    assert usage_since(u(300, 120, 30), u(200, 80, 20)) == u(100, 40, 10)
    assert usage_since(u(100, 0, 10), None) == u(100, 0, 10)
    assert usage_since(u(50, 0, 5), u(200, 80, 20)) == u(50, 0, 5)  # Codex bản khác không cộng dồn
    assert sum_usage([None, u(1, 2, 3), u(10, 20, 30)]) == u(11, 22, 33)
    assert sum_usage([None]) is None and sum_usage([]) is None


def test_codex_exec_returns_session_usage_only_when_known(tmp_path, monkeypatch):
    lines = ['{"type":"thread.started","thread_id":"t"}']

    async def fake_run(cmd, cwd, stdin_text=None, timeout=60, **_):
        return 0, "\n".join(lines), ""

    monkeypatch.setattr(codex, "run", fake_run)
    call = lambda: asyncio.run(codex.codex_exec("p", tmp_path, "read-only", None, 10))  # noqa: E731
    assert "session_usage" not in call()
    lines.append(_done(input_tokens=7))
    assert call()["session_usage"] == u(7, 0, 1)


class Metered(FakeCodex):
    """Mỗi lượt tốn 100/40/10 token; báo số cộng dồn theo phiên như Codex thật."""

    async def __call__(self, *a, **kw):
        res = await super().__call__(*a, **kw)
        n = self.turns = getattr(self, "turns", {})
        n[res["session_id"]] = n.get(res["session_id"], 0) + 1
        k = n[res["session_id"]]
        return {**res, "session_usage": u(100 * k, 40 * k, 10 * k)}


def test_team_does_not_count_a_resumed_session_twice(repo, monkeypatch):  # noqa: F811
    fake = Metered(repo, implementer=[write("tinh.py", WRONG), write("tinh.py", FIXED)], tester=[TEST_FILE],
                   reviewer=[verdict("APPROVE")])
    out = run(fake, monkeypatch, repo)
    assert out["status"] == "passed" and out["codex_calls"] == 4
    assert [s["usage"] for s in out["steps"]] == [u(100, 40, 10)] * 4
    assert out["usage"] == u(400, 160, 40)
    shown = _plan(repo)["runs"][0]  # người dùng xem được trên trang: tổng, và riêng từng vai
    assert shown["usage"] == out["usage"]
    assert [(e["title"], e.get("usage")) for e in shown["events"] if e["title"] != "test"] == [
        (s["role"], u(100, 40, 10)) for s in out["steps"]]


def test_no_usage_keys_when_codex_reports_none(repo, monkeypatch):  # noqa: F811
    out = run(FakeCodex(repo, implementer=[write("tinh.py", FIXED)]), monkeypatch, repo, write_tests=False, review=False)
    assert out["status"] == "passed" and "usage" not in out and "usage" not in out["steps"][0]


def test_parallel_adds_up_every_task(repo, monkeypatch):  # noqa: F811
    async def fake(prompt, cwd, *a, **kw):
        return {"exit_code": 0, "session_id": "s", "codex_report": "## Done\n- ok", "errors": [], "stderr_tail": "",
                **({} if "KHONG SO" in prompt else {"session_usage": u(100, 40, 10)})}

    monkeypatch.setattr(parallel, "codex_exec", fake)
    tasks = [ParallelTask(name=n, plan=p) for n, p in (("a", "x"), ("b", "x"), ("c", "KHONG SO"))]
    out = asyncio.run(parallel.run_parallel(repo, tasks, commit=False))
    assert out["usage"] == u(200, 80, 20)
    assert [t.get("usage") for t in out["tasks"]] == [u(100, 40, 10), u(100, 40, 10), None]
    shown = {e["title"]: e.get("usage") for e in _plan(repo)["runs"][0]["events"]}
    assert shown == {"a": u(100, 40, 10), "b": u(100, 40, 10), "c": None}


def test_followup_does_not_show_session_total_as_one_run(repo, monkeypatch):  # noqa: F811
    async def fake(*a, **kw):
        return {"exit_code": 0, "session_id": "s", "codex_report": "ok", "errors": [], "stderr_tail": "",
                "session_usage": u(100, 40, 10)}

    monkeypatch.setattr(tools, "codex_exec", fake)
    assert asyncio.run(tools.codex_run_plan("p", str(repo)))["session_usage"] == u(100, 40, 10)
    assert asyncio.run(tools.codex_followup("s", "m", str(repo)))["session_usage"] == u(100, 40, 10)
    followup, plan = _plan(repo)["runs"][:2]
    assert "usage" not in followup and plan["usage"] == u(100, 40, 10)
