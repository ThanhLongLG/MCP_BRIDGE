"""Test codex_run_team bằng Codex giả: không gọi Codex thật, không tốn hạn mức.

Chạy:  .venv\\Scripts\\python -m pytest -q
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import team
from codex_bridge.roles import is_test_path, reviewer_approved
from codex_bridge.verify import parse_cmd, run_verify

PY = Path(sys.executable).as_posix()
VERIFY = f"{PY} check.py"
BUG = "def cong(a, b):\n    return a - b\n"
FIXED = "def cong(a, b):\n    return a + b\n"
WRONG = "def cong(a, b):\n    return a * b\n"


def _git(d: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=d, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    # BUG/WRONG/FIXED dài bằng nhau và được ghi trong cùng một giây: .pyc (kiểm tra mtime theo giây
    # + kích thước) sẽ bị coi là còn hợp lệ và check.py chạy code cũ. Tắt bytecode cache cho lệnh verify.
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    (tmp_path / "tinh.py").write_text(BUG)
    (tmp_path / "check.py").write_text(
        "import sys\nfrom tinh import cong\nsys.exit(0 if cong(2, 3) == 5 and cong(-1, 1) == 0 else 1)\n"
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return tmp_path


class FakeCodex:
    """Mỗi vai có một hàng đợi hành động; mỗi hành động sửa file và trả về báo cáo."""

    def __init__(self, cwd: Path, **queues):
        self.cwd, self.queues, self.calls = cwd, {k: list(v) for k, v in queues.items()}, []
        self.settings = []

    async def __call__(self, prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None, schema=None):
        if prompt.startswith("You are the TESTER"):
            role = "tester"
        elif prompt.startswith("You are the REVIEWER"):
            role = "reviewer"
        else:
            role = "implementer"
        self.calls.append((role, sandbox, resume_session))
        self.settings.append((role, model, effort))
        report = self.queues[role].pop(0)(self.cwd)
        return {
            "exit_code": 0,
            "session_id": resume_session or f"{role}-session",
            "codex_report": report,
            "errors": [],
            "stderr_tail": "",
        }


def write(name: str, text: str, report: str = "## Done\n- ok"):
    def act(cwd: Path) -> str:
        (cwd / name).write_text(text)
        return report

    return act


def noop(cwd: Path) -> str:
    return "## Done\n- nothing"


def verdict(v: str):
    return lambda cwd: f"## Issues\n- none\nVERDICT: {v}"


TEST_FILE = write("test_tinh.py", "from tinh import cong\n\ndef test_add():\n    assert cong(2, 3) == 5\n")


def run(fake: FakeCodex, monkeypatch, cwd: Path, **kw) -> dict:
    monkeypatch.setattr(team, "codex_exec", fake)
    kw.setdefault("verify_cmd", VERIFY)
    return asyncio.run(team.run_team("fix cong", "1. return a + b", cwd, **kw))


def test_passes_first_round(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[TEST_FILE], reviewer=[verdict("APPROVE")])
    out = run(fake, monkeypatch, repo)
    assert out["status"] == "passed"
    assert out["codex_calls"] == 3
    assert [c[0] for c in fake.calls] == ["implementer", "tester", "reviewer"]
    assert ("reviewer", "read-only", None) in fake.calls


def test_tester_works_from_the_plan_not_the_implementer_report(repo, monkeypatch):
    prompts = []

    class Recorder(FakeCodex):
        async def __call__(self, prompt, *a, **kw):
            prompts.append(prompt)
            return await super().__call__(prompt, *a, **kw)

    fake = Recorder(repo, implementer=[write("tinh.py", FIXED, report="## Done\n- CONG TRA VE SO DUONG")],
                    tester=[TEST_FILE], reviewer=[verdict("APPROVE")])
    assert run(fake, monkeypatch, repo)["status"] == "passed"
    assert "1. return a + b" in prompts[1] and "tinh.py" in prompts[1]  # có plan và danh sách file
    assert "CONG TRA VE SO DUONG" not in prompts[1]


def test_failing_verify_skips_reviewer(repo, monkeypatch):
    fake = FakeCodex(
        repo,
        implementer=[write("tinh.py", WRONG), write("tinh.py", FIXED)],
        tester=[TEST_FILE],
        reviewer=[verdict("APPROVE")],
    )
    out = run(fake, monkeypatch, repo)
    assert out["status"] == "passed"
    # Vòng 1 test fail: không gọi reviewer, implementer sửa luôn theo lỗi test.
    assert [c[0] for c in fake.calls] == ["implementer", "tester", "implementer", "reviewer"]
    assert out["codex_calls"] == 4 and "review" not in out["rounds"][0]
    assert fake.calls[2] == ("implementer", "workspace-write", "implementer-session")
    # Chỉ vòng cuối giữ output kiểm tra; vòng trước chỉ còn đường dẫn log.
    assert "output_tail" not in out["rounds"][0]["verify"] and out["rounds"][0]["verify"]["log"]
    assert "output_tail" in out["rounds"][1]["verify"]


def test_fixes_after_reviewer_feedback_in_same_session(repo, monkeypatch):
    fake = FakeCodex(
        repo,
        implementer=[
            write("tinh.py", FIXED, report="## Done\n- ok\n## Problems / questions for the planner\n- none"),
            write("tinh.py", FIXED + "# checked\n"),
        ],
        tester=[TEST_FILE],
        reviewer=[lambda c: "## Issues\n- tinh.py:1 add a comment\nVERDICT: CHANGES_REQUESTED", verdict("APPROVE")],
    )
    out = run(fake, monkeypatch, repo)
    assert out["status"] == "passed"
    assert len(out["rounds"]) == 2 and out["codex_calls"] == 5
    assert fake.calls[3] == ("implementer", "workspace-write", "implementer-session")
    # Báo cáo reviewer chỉ nằm trong steps, rounds chỉ trỏ tới nó.
    review = out["rounds"][0]["review"]
    assert "report" not in review and review["approved"] is False
    assert out["steps"][review["step"]]["role"] == "reviewer"
    # Chỉ bước cuối và lần review cuối giữ báo cáo; bước khác chỉ còn mục câu hỏi/lỗi.
    roles = [s["role"] for s in out["steps"]]
    assert roles == ["implementer", "tester", "reviewer", "implementer", "reviewer"]
    assert [("report" in s, "brief" in s) for s in out["steps"]] == [(False, True)] * 4 + [(True, False)]
    assert out["steps"][0]["brief"] == "- none"
    assert "add a comment" in out["steps"][2]["brief"]


def test_stops_when_implementer_changes_nothing(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[write("tinh.py", WRONG), noop], tester=[], reviewer=[])
    out = run(fake, monkeypatch, repo, write_tests=False, review=False)
    assert out["status"] == "stuck_no_changes"


def test_stops_on_same_failure(repo, monkeypatch):
    fake = FakeCodex(
        repo,
        implementer=[write("tinh.py", WRONG), write("tinh.py", WRONG + "# try 2\n")],
        tester=[],
        reviewer=[],
    )
    out = run(fake, monkeypatch, repo, write_tests=False, review=False)
    assert out["status"] == "stuck_same_failure"


def test_tester_must_not_touch_source(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[write("tinh.py", WRONG)], tester=[write("tinh.py", FIXED)], reviewer=[])
    out = run(fake, monkeypatch, repo)
    assert out["status"] == "tester_touched_source"
    assert out["tester_source_files"] == ["tinh.py"]


def test_tester_may_write_dotnet_tests(repo, monkeypatch):
    def tester(cwd):
        (cwd / "App.Tests" / "Unit").mkdir(parents=True)
        (cwd / "App.Tests" / "Unit" / "PaymentTests.cs").write_text("class PaymentTests {}\n")
        return "## Tests added\n- ok"

    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[tester], reviewer=[verdict("APPROVE")])
    assert run(fake, monkeypatch, repo)["status"] == "passed"


def test_codex_budget(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[TEST_FILE], reviewer=[])
    out = run(fake, monkeypatch, repo, max_codex_calls=2)
    assert out["status"] == "codex_budget_exhausted"
    assert out["codex_calls"] == 2


def test_max_rounds(repo, monkeypatch):
    fake = FakeCodex(
        repo,
        implementer=[write("tinh.py", WRONG), write("tinh.py", BUG)],
        tester=[],
        reviewer=[verdict("CHANGES_REQUESTED"), lambda c: "## Issues\n- still wrong\nVERDICT: CHANGES_REQUESTED"],
    )
    out = run(fake, monkeypatch, repo, write_tests=False, max_rounds=2)
    assert out["status"] == "max_rounds_reached"


def test_final_verify_runs_full_command(repo, monkeypatch):
    (repo / "full.py").write_text("import sys\nsys.exit(3)\n")
    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[], reviewer=[])
    out = run(fake, monkeypatch, repo, write_tests=False, review=False, verify_cmd=f"{PY} full.py",
              quick_verify_cmd=VERIFY)
    assert out["rounds"][0]["verify"]["passed"]
    assert out["status"] == "final_verify_failed"


def test_disallowed_command_spends_no_codex_call(repo, monkeypatch):
    fake = FakeCodex(repo, implementer=[], tester=[], reviewer=[])
    with pytest.raises(ValueError):
        run(fake, monkeypatch, repo, verify_cmd="powershell -c dir")
    assert fake.calls == []


def test_verify_timeout(repo):
    (repo / "slow.py").write_text("import time\ntime.sleep(10)\n")
    v = asyncio.run(run_verify(f"{PY} slow.py", repo, timeout=1))
    assert v["timed_out"] and not v["passed"]


def test_parse_cmd_keeps_quoted_argument():
    argv = parse_cmd('python -c "print(1 + 1)"')
    assert argv[1:] == ["-c", "print(1 + 1)"]


@pytest.mark.parametrize(
    "report,expected",
    [
        ("x\nVERDICT: APPROVE", True),
        ("VERDICT: CHANGES_REQUESTED\n", False),
        ("no verdict", None),
        ("**VERDICT: APPROVE**", True),
        ("## Verdict: Approved.", True),
        ("```\nVERDICT: APPROVE\n```", True),
        ("**VERDICT: CHANGES_REQUESTED**", False),
        ("VERDICT: NOT APPROVED", False),
        ("VERDICT: DISAPPROVE", False),
        ("VERDICT: APPROVE after fixing a.py:3", False),
        ("VERDICT: APPROVE\nVERDICT: CHANGES_REQUESTED", False),
    ],
)
def test_reviewer_verdict(report, expected):
    assert reviewer_approved(report) is expected


@pytest.mark.parametrize(
    "path,expected",
    [
        ("test_tinh.py", True),
        ("tests/helpers.py", True),
        ("src/app.test.ts", True),
        ("pkg/foo_test.go", True),
        ("conftest.py", True),
        ("tinh.py", False),
        ("latest.py", False),
        ("contest/main.py", False),
        # .NET, Java, Swift, Ruby, Django, Cypress
        ("BaoCaoDACS.Tests/Unit/PaymentTests.cs", True),
        ("BaoCaoDACS.Tests/Integration/AppFactory.cs", True),
        ("MyApp.UnitTests/Helpers.cs", True),
        ("integration-tests/setup.js", True),
        ("MyAppUITests/Flow.swift", True),
        ("src/FooTest.java", True),
        ("app/user_spec.rb", True),
        ("shop/tests.py", True),
        ("cypress/support/commands.ts", True),
        ("BaoCaoDACS/Services/PaymentService.cs", False),
        ("BaoCaoDACS/BaoCaoDACS.csproj", False),
        ("src/Contest.cs", False),
        ("src/Latest.java", False),
        ("Models/ProductSpec.cs", False),
        ("attestation/run.py", False),
    ],
)
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected


def test_role_settings_override_shared_settings(repo, monkeypatch):
    from codex_bridge.roles import RoleSetting

    fake = FakeCodex(repo, implementer=[write("tinh.py", FIXED)], tester=[TEST_FILE], reviewer=[verdict("APPROVE")])
    out = run(fake, monkeypatch, repo, model="m-main", reasoning_effort="medium",
              role_settings={"reviewer": RoleSetting(reasoning_effort="low"), "tester": RoleSetting(model="m-small")})
    assert out["status"] == "passed"
    assert fake.settings == [
        ("implementer", "m-main", "medium"),
        ("tester", "m-small", "medium"),
        ("reviewer", "m-main", "low"),
    ]


def test_bad_settings_fail_before_any_codex_call(repo, monkeypatch):
    from codex_bridge.roles import RoleSetting

    fake = FakeCodex(repo, implementer=[], tester=[], reviewer=[])
    with pytest.raises(ValueError):
        run(fake, monkeypatch, repo, reasoning_effort="high; rm -rf")
    with pytest.raises(ValueError):
        run(fake, monkeypatch, repo, role_settings={"boss": RoleSetting(reasoning_effort="low")})
    assert fake.calls == []
