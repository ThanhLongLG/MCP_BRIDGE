"""Che khoá bí mật trong log, trang plan-view và kết quả trả về. Mọi khoá ở đây đều là giả."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from codex_bridge import agy, codex, team, tools
from codex_bridge.redact import MARK, redact
from codex_bridge.roles import render_review, reviewer_approved
from codex_bridge.verify import run_verify
from codex_bridge.workspace import list_logs, save_log
from tests.test_team import FIXED, FakeCodex, repo, verdict, write  # noqa: F401

# Ghép từ nhiều mảnh để GitHub không tưởng là khoá thật.
OPENAI = "sk-" + "proj-" + "a1B2c3D4" * 5
RANDOM = "x9Y8z7W6" * 3
PEM = "-----BEGIN RSA " + "PRIVATE KEY-----\n" + ("MIIEow1BAAKCAQEA" * 4 + "\n") * 3 + "-----END RSA " + "PRIVATE KEY-----"


@pytest.mark.parametrize("secret", [
    OPENAI, "sk-" + "ant-api03-" + RANDOM, "ghp_" + "a1B2" * 9, "github_pat_" + "a1B2_" * 10, "AIza" + "Sy1" * 11,
    "AKIA" + "ABCD1234" * 2, "xoxb-" + "123456-abcdef", "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ" + "zdWIiOiIxMjM0In0." + "SflKxwRJSMeKKF2QT4", PEM,
    PEM.replace("\n", "\n+"), PEM.replace("\n", "\n-"), PEM.rsplit("\n", 1)[0],  # trong diff; bị cắt mất dòng END
])
def test_known_key_formats_are_removed(secret):
    assert redact(f"trước {secret} sau").split() == ["trước", MARK, "sau"]


@pytest.mark.parametrize("text", [
    f"OPENAI_API_KEY={RANDOM}", f"+GEMINI_API_KEY={RANDOM}", f'api_key = "{RANDOM}"', f"'secretKey': '{RANDOM}'",
    f'{{"password": "{RANDOM}"}}', json.dumps({"out": f'API_KEY="{RANDOM}"'}), f"  password: {RANDOM}", f"+  db.password: {RANDOM}\n",
    f"postgres://admin:{RANDOM}@db.local/app", f"Authorization: Bearer {RANDOM}", f"JWT_SECRET={RANDOM}\nPORT=80", f"BOT_TOKEN={RANDOM}",
])
def test_only_the_value_is_hidden(text):
    out = redact(text)
    assert RANDOM not in out and out == text.replace(RANDOM, MARK)
    assert redact(out) == out


@pytest.mark.parametrize("text", [
    "", "SECRET_KEY = os.environ['SECRET_KEY']", "SECRET_KEY=os.environ['SECRET_KEY']", "password = hash_password(raw_password)",
    "def login(password: str, api_key: Optional[str]):", "  password: string;", 'password="${DB_PASSWORD}"', 'api_key: "{{ api_key }}"',
    "API_KEY=<your-key-here>", 'class="sk-loading-spinner-container"', "task-0123456789abcdef0123456789", "http://localhost:3000/a@b",
    "git@github.com:me/repo.git", "3f2a9c1d4e5b6a7980c1d2e3f4a5b6c7d8e9f0a1", "01a2a1e7-44a3-7261-85b2-ee0ab7edd9bd",
    "input_tokens: 45145123", "Bearer token-is-missing-from-the-request", 'label = "Mật khẩu"; password_label = "Nhập mật khẩu"',
])
def test_normal_text_is_untouched(text):
    assert redact(text) == text


def test_non_text_is_returned_as_is():
    assert redact(None) is None and redact(3) == 3 and redact({"a": 1}) == {"a": 1}


@pytest.mark.parametrize("piece", ["sk-", "-eyJabcdefghijk", "-----BEGIN PRIVATE KEY-----", "://a:", "password: abc,", "-", "a", " "])
def test_hostile_output_does_not_hang(piece):
    t0 = time.perf_counter()
    redact(piece * (300_000 // len(piece)))
    assert time.perf_counter() - t0 < 5


# --- ở những chỗ thật sự ghi ra ngoài -------------------------------------------------------------------


def _everything(root: Path) -> str:
    return "\n".join(f.read_text(encoding="utf-8") for f in (root / ".codex-bridge").iterdir() if f.name != "plan-view.html")


def test_logs_and_old_log_previews(tmp_path):
    path = Path(save_log(tmp_path, "plan", f"dùng {OPENAI}"))
    assert path.read_text(encoding="utf-8") == f"dùng {MARK}"
    path.write_text(OPENAI, encoding="utf-8")  # log của bản cũ, chưa được che
    assert list_logs(tmp_path, 1)[0]["preview"] == MARK


def test_verify_output(tmp_path):
    (tmp_path / "t.py").write_text(f"print({OPENAI!r}); print({PEM!r}); print('end')", encoding="utf-8")
    v = asyncio.run(run_verify(f"{Path(sys.executable).as_posix()} t.py", tmp_path))
    assert v["output_tail"].split() == [MARK, MARK, "end"] and OPENAI not in _everything(tmp_path)


def test_agent_results(tmp_path, monkeypatch):
    async def codex_run(cmd, cwd, stdin_text=None, timeout=60, **_):
        Path(cmd[cmd.index("-o") + 1]).write_text(f"## Done\n- {OPENAI}", encoding="utf-8")
        return 1, json.dumps({"type": "error", "message": f"bad key {OPENAI}"}), f"stderr {OPENAI}"

    async def agy_run(cmd, cwd, stdin_text=None, timeout=60):
        return 0, json.dumps({"event": "result", "result": {"status": "ERROR", "response": OPENAI, "error": {"key": 1}}}), OPENAI

    monkeypatch.setattr(codex, "run", codex_run)
    monkeypatch.setattr(agy, "run", agy_run)
    res = asyncio.run(codex.codex_exec("p", tmp_path, "read-only", None, 10))
    assert OPENAI not in json.dumps(res) and res["errors"] == [f"bad key {MARK}"] and res["stderr_tail"] == f"stderr {MARK}"
    res = asyncio.run(agy.agy_exec("p", tmp_path, None, 10))
    assert res["codex_report"] == res["stderr_tail"] == MARK and res["errors"] == [{"key": 1}]


def test_live_step_is_hidden_before_it_is_cut():
    cmd = "x " * 85 + OPENAI  # khoá nằm vắt qua chỗ cắt 200 ký tự
    line = json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": cmd}})
    assert "sk-" not in codex.describe_event(line, Path("."))


def test_review_json_stays_valid():
    issue = {"severity": "blocking", "file": "a.py", "line": 1, "problem": f'has API_KEY="{RANDOM}" and {OPENAI}', "fix": "Remove."}
    text = render_review(redact(json.dumps({"issues": [issue], "verdict": "CHANGES_REQUESTED"})))
    assert reviewer_approved(text) is False and RANDOM not in text and OPENAI not in text and text.count(MARK) == 2


def test_team_leaves_no_key_in_logs_or_page_but_agents_get_the_real_plan(repo, monkeypatch):  # noqa: F811
    prompts = []

    class Recorder(FakeCodex):
        async def __call__(self, prompt, *a, **kw):
            prompts.append(prompt)
            return await super().__call__(prompt, *a, **kw)

    fake = Recorder(repo, implementer=[write("tinh.py", FIXED + f"KEY = {OPENAI!r}\n")], reviewer=[verdict("APPROVE")])
    monkeypatch.setattr(team, "codex_exec", fake)
    out = asyncio.run(team.run_team(f"goal {OPENAI}", f"plan {OPENAI}", repo, f"{Path(sys.executable).as_posix()} check.py", write_tests=False))
    assert out["status"] == "passed"
    saved = _everything(repo)
    assert "tinh.py" in saved and MARK in saved and OPENAI not in saved
    assert OPENAI in prompts[0]  # việc giao cho Codex giữ nguyên
    assert f"+KEY = {OPENAI!r}" in prompts[1]  # reviewer phải thấy đúng code để báo lỗi


def test_claude_still_sees_the_real_diff(repo):  # noqa: F811
    (repo / "tinh.py").write_text(f"KEY = {OPENAI!r}\n")
    assert OPENAI in asyncio.run(tools.codex_review_changes(str(repo)))["diff"]


def test_hook_hides_keys_and_a_copied_hook_writes_no_diff(repo, tmp_path_factory):  # noqa: F811
    script = Path(__file__).resolve().parent.parent / "scripts" / "plan_touch.py"
    alone = tmp_path_factory.mktemp("le") / "scripts" / "plan_touch.py"
    alone.parent.mkdir()
    alone.write_bytes(script.read_bytes())
    (repo / "tinh.py").write_text(f"KEY = {OPENAI!r}\n")
    plan = repo / ".codex-bridge" / "plan.js"
    plan.parent.mkdir()
    event = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": str(repo / "tinh.py")}, "cwd": str(repo)})
    for path, expected in ((script, f"+KEY = '{MARK}'"), (alone, "")):
        plan.write_text('window.PLAN = {"steps": []};', encoding="utf-8")
        # Chạy như Claude Code gọi: từ thư mục khác, bằng tiến trình riêng.
        subprocess.run([sys.executable, str(path)], input=event, text=True, cwd=alone.parent, check=True,
                       env={**os.environ, "CLAUDE_PROJECT_DIR": str(repo)})
        edit = json.loads(plan.read_text(encoding="utf-8").split("=", 1)[1].rstrip().rstrip(";"))["edits"][0]
        assert edit["plus"] == 1 and OPENAI not in edit["diff"]
        assert expected in edit["diff"] if expected else edit["diff"] == ""
