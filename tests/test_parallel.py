"""Test codex_run_parallel / review_branch / worktree_cleanup bằng Codex giả (không tốn hạn mức)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import parallel, team, tools
from codex_bridge.parallel import ParallelTask
from codex_bridge.worktree import slug

PY = Path(sys.executable).as_posix()


def _git(d: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=d, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "app"
    r.mkdir()
    (r / "a.py").write_text("A = 1\n")
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "init")
    return r


class FakeCodex:
    """Ghi file theo chỉ dẫn trong plan ("WRITE <file>"), có trễ để đo số việc chạy cùng lúc."""

    def __init__(self, delay: float = 0.2):
        self.delay, self.running, self.peak, self.calls = delay, 0, 0, 0

    async def __call__(self, prompt, cwd, sandbox, model, timeout, resume_session=None, effort=None):
        self.running += 1
        self.peak = max(self.peak, self.running)
        self.calls += 1
        await asyncio.sleep(self.delay)
        if prompt.startswith("You are the REVIEWER"):
            report = "## Issues\n- none\nVERDICT: APPROVE"
        else:
            for line in prompt.splitlines():
                if line.startswith("WRITE "):
                    (Path(cwd) / line[6:].strip()).write_text("x = 1\n")
            report = "## Done\n- ok"
        self.running -= 1
        return {"exit_code": 0, "session_id": "s", "codex_report": report, "errors": [], "stderr_tail": ""}


def run(repo, monkeypatch, tasks, **kw):
    fake = FakeCodex()
    monkeypatch.setattr(parallel, "codex_exec", fake)
    monkeypatch.setattr(team, "codex_exec", fake)
    out = asyncio.run(parallel.run_parallel(repo, tasks, **kw))
    return out, fake


def test_runs_in_separate_worktrees_and_commits(repo, monkeypatch):
    tasks = [ParallelTask(name=f"viec {i}", plan=f"WRITE f{i}.py") for i in range(3)]
    out, fake = run(repo, monkeypatch, tasks, max_parallel=2)
    assert fake.peak == 2, "phải chạy song song nhưng không quá max_parallel"
    assert [t["status"] for t in out["tasks"]] == ["done"] * 3
    for i, t in enumerate(out["tasks"]):
        assert t["branch"] == f"codex/viec-{i}"
        assert t["files"] == [f"f{i}.py"] and t["commit"]
        assert Path(t["worktree"]).parent.name == "app.codex-wt"
    assert not (repo / "f0.py").exists(), "thư mục chính không bị đụng vào"
    assert out["overlapping_files"] == {}


def test_reports_overlapping_files(repo, monkeypatch):
    tasks = [ParallelTask(name="mot", plan="WRITE same.py"), ParallelTask(name="hai", plan="WRITE same.py")]
    out, _ = run(repo, monkeypatch, tasks)
    assert out["overlapping_files"] == {"same.py": ["mot", "hai"]}
    assert any("xung đột" in w for w in out["warnings"])


def test_task_with_verify_runs_team(repo, monkeypatch):
    (repo / "ok.py").write_text("")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "ok")
    task = ParallelTask(name="team", plan="WRITE t.py", verify_cmd=f"{PY} ok.py")
    out, fake = run(repo, monkeypatch, [task])
    t = out["tasks"][0]
    assert t["status"] == "passed" and t["rounds"] == 1
    assert t["codex_calls"] == 3  # implementer + tester + reviewer
    assert "brief" in t and "report" not in t and t["report_log"]


def test_warns_about_uncommitted_main(repo, monkeypatch):
    (repo / "a.py").write_text("A = 2\n")
    out, _ = run(repo, monkeypatch, [ParallelTask(name="x", plan="WRITE x.py")])
    assert any("chưa commit" in w for w in out["warnings"])


def test_rejects_duplicate_names_before_any_work(repo, monkeypatch):
    with pytest.raises(ValueError):
        run(repo, monkeypatch, [ParallelTask(name="Xuất CSV", plan="p"), ParallelTask(name="xuat csv", plan="p")])
    assert not (repo.parent / "app.codex-wt").exists()


def test_rejects_existing_branch_and_cleans_up(repo, monkeypatch):
    _git(repo, "branch", "codex/b")
    with pytest.raises(ValueError):
        run(repo, monkeypatch, [ParallelTask(name="a", plan="p"), ParallelTask(name="b", plan="p")])
    assert "codex/a" not in _git(repo, "worktree", "list")


def test_review_branch_and_cleanup(repo, monkeypatch):
    out, _ = run(repo, monkeypatch, [ParallelTask(name="csv", plan="WRITE csv.py")])
    review = asyncio.run(tools.codex_review_branch(str(repo), "codex/csv"))
    assert review["files"] == ["csv.py"] and "+x = 1" in review["diff"] and len(review["commits"]) == 1

    # Một worktree còn thay đổi chưa commit thì không bị gỡ nếu không force.
    out2, _ = run(repo, monkeypatch, [ParallelTask(name="dirty", plan="WRITE d.py")], commit=False)
    res = asyncio.run(tools.codex_worktree_cleanup(str(repo)))
    assert [r["branch"] for r in res["removed"]] == ["codex/csv"]
    assert [r["branch"] for r in res["skipped"]] == ["codex/dirty"]
    res = asyncio.run(tools.codex_worktree_cleanup(str(repo), names=["dirty"], force=True))
    assert [r["branch"] for r in res["removed"]] == ["codex/dirty"]
    assert "codex/csv" in _git(repo, "branch"), "nhánh được giữ lại sau khi dọn"
    assert not (repo.parent / "app.codex-wt").exists(), "thư mục worktree rỗng được dọn luôn"


def test_needs_a_commit(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q")
    with pytest.raises(ValueError, match="chưa có commit"):
        run(tmp_path, monkeypatch, [ParallelTask(name="x", plan="p")])


@pytest.mark.parametrize(
    "name,expected", [("Xuất báo cáo CSV", "xuat-bao-cao-csv"), ("Đăng nhập", "dang-nhap"), ("  a/b  ", "a-b")]
)
def test_slug(name, expected):
    assert slug(name) == expected
