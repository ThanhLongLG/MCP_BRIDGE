"""Mốc mỗi vòng của codex_run_team: chụp và quay lại. Dùng Codex giả, không tốn hạn mức."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codex_bridge import checkpoint, parallel, team, tools
from codex_bridge.git import GitError
from codex_bridge.parallel import ParallelTask

PASS = f"{Path(sys.executable).as_posix()} -c pass"


def _git(d: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=d, check=True, capture_output=True, encoding="utf-8").stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "app"
    (r / "src").mkdir(parents=True)
    for name in ("a.txt", "b.txt", "src/c.txt"):
        (r / name).write_bytes(b"v0\n")
    (r / ".gitignore").write_bytes(b"secret.env\n")
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
                 ["config", "core.autocrlf", "false"], ["add", "."], ["commit", "-qm", "init"]):
        _git(r, *args)
    return r


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and not {".git", ".codex-bridge"} & set(p.relative_to(root).parts)}


def _state(root: Path) -> tuple[str, ...]:
    """Những thứ của người dùng mà việc chụp / quay lại không được đụng tới."""
    return (_git(root, "rev-parse", "HEAD"), _git(root, "branch", "-a"), _git(root, "ls-files", "--stage"),
            _git(root, "stash", "list"), _git(root, "log", "--oneline"))


def _refs(root: Path) -> list[str]:
    return _git(root, "for-each-ref", "--format=%(refname)", "refs/codex-bridge/").split()


def _save(cwd: Path, name: str = "r1") -> str:
    ref = f"{checkpoint.new_run()}/{name}"
    asyncio.run(checkpoint.save(cwd, ref))
    return ref


def _restore(cwd: Path, ref: str) -> dict:
    return asyncio.run(tools.codex_restore_checkpoint(str(cwd), ref, apply=True))


# --- chụp và quay lại ---------------------------------------------------------------------------------


def test_restore_brings_back_edits_new_and_deleted_files_and_can_be_undone(repo):
    (repo / "b.txt").write_bytes(b"staged\n")
    _git(repo, "add", "b.txt")
    (repo / "b.txt").write_bytes(b"staged, then edited\n")
    (repo / "a.txt").write_bytes(b"round 1\r\nmixed\n")
    (repo / "tệp mới [1].txt").write_bytes(b"new in round 1\n")
    (repo / "bin.dat").write_bytes(bytes(range(256)))
    (repo / "secret.env").write_bytes(b"old\n")
    state, before = _state(repo), _files(repo)
    ref = _save(repo)
    assert _state(repo) == state and _files(repo) == before

    (repo / "a.txt").write_bytes(b"broken\n")
    (repo / "tệp mới [1].txt").unlink()
    (repo / "src" / "c.txt").unlink()
    (repo / "bin.dat").write_bytes(b"x")
    (repo / "deep" / "er").mkdir(parents=True)
    (repo / "deep" / "er" / "junk.txt").write_bytes(b"made later\n")
    after = _files(repo)

    out = _restore(repo, ref)
    assert _files(repo) == before and _state(repo) == state
    assert out["deleted_files"] == ["deep/er/junk.txt"] and not (repo / "deep").exists()
    assert sorted(out["restored_files"]) == ["a.txt", "bin.dat", "src/c.txt", "tệp mới [1].txt"]

    _restore(repo, out["undo"])
    assert _files(repo) == after and _state(repo) == state


def test_ignored_files_and_caches_are_left_alone(repo):
    ref = _save(repo)
    (repo / "secret.env").write_bytes(b"mine\n")
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__" / "x.pyc").write_bytes(b"1")
    out = _restore(repo, ref)
    assert out["restored_files"] == out["deleted_files"] == []
    assert (repo / "secret.env").read_bytes() == b"mine\n" and (repo / "__pycache__" / "x.pyc").exists()


def test_file_that_was_ignored_is_never_deleted(repo):
    """Codex sửa .gitignore: file bí mật của người dùng lộ ra như file mới, quay lại không được xoá nó."""
    (repo / ".gitignore").write_bytes(b"secret.env\nbuild/\n")
    (repo / "secret.env").write_bytes(b"key\n")
    (repo / "build").mkdir()
    (repo / "build" / "dữ liệu.bin").write_bytes(b"1")
    ref = _save(repo)
    (repo / ".gitignore").write_bytes(b"\n")
    (repo / "made.txt").write_bytes(b"1")
    preview = asyncio.run(tools.codex_restore_checkpoint(str(repo), ref))
    out = _restore(repo, ref)
    assert preview["would_delete"] == out["deleted_files"] == ["made.txt"]
    assert (repo / "secret.env").read_bytes() == b"key\n" and (repo / "build" / "dữ liệu.bin").exists()


def test_subfolder_run_only_touches_that_subfolder(repo):
    ref = _save(repo / "src")
    (repo / "src" / "c.txt").write_bytes(b"broken\n")
    (repo / "src" / "new.txt").write_bytes(b"n\n")
    (repo / "a.txt").write_bytes(b"user is editing this\n")
    out = _restore(repo / "src", ref)
    assert out["restored_files"] == ["c.txt"] and out["deleted_files"] == ["new.txt"]
    assert (repo / "src" / "c.txt").read_bytes() == b"v0\n" and (repo / "a.txt").read_bytes() == b"user is editing this\n"


def test_file_replaced_by_folder_and_back(repo):
    ref = _save(repo)
    (repo / "a.txt").unlink()
    (repo / "a.txt").mkdir()
    (repo / "a.txt" / "inner.txt").write_bytes(b"1")
    before = _files(repo)
    undo = _restore(repo, ref)["undo"]
    assert (repo / "a.txt").read_bytes() == b"v0\n"
    _restore(repo, undo)
    assert _files(repo) == before


@pytest.mark.parametrize("autocrlf, attributes", [("true", b""), ("input", b""), ("false", b"* text=auto eol=crlf\n")])
def test_line_endings_are_kept_byte_for_byte(repo, autocrlf, attributes):
    """Git tự đổi LF/CRLF khi khôi phục (Windows mặc định autocrlf=true); mốc phải giữ nguyên."""
    (repo / ".gitattributes").write_bytes(attributes)
    (repo / "crlf.txt").write_bytes(b"1\r\n2\r\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "x")
    _git(repo, "config", "core.autocrlf", autocrlf)
    (repo / "mixed.txt").write_bytes(b"1\r\n2\n3\r\n")
    before, status = _files(repo), _git(repo, "status", "--short")
    ref = _save(repo)
    for name in ("a.txt", "crlf.txt", "mixed.txt"):
        (repo / name).write_bytes(b"broken\n")
    (repo / "src" / "c.txt").unlink()
    _restore(repo, ref)
    assert _files(repo) == before and _git(repo, "status", "--short") == status


def test_preview_changes_nothing(repo):
    ref = _save(repo)
    (repo / "a.txt").write_bytes(b"later\n")
    (repo / "new.txt").write_bytes(b"later\n")
    before, refs = _files(repo), _refs(repo)
    out = asyncio.run(tools.codex_restore_checkpoint(str(repo), ref))
    assert out["would_restore"] == ["a.txt"] and out["would_delete"] == ["new.txt"] and "a.txt" in out["diff_stat"]
    assert _files(repo) == before and _refs(repo) == refs


def test_damaged_index_cache_is_rebuilt(repo):
    _save(repo)
    cache = next((repo / ".git" / "codex-bridge").glob("index-*"))
    cache.write_bytes(b"not an index")
    ref = _save(repo, "r2")
    (repo / "a.txt").write_bytes(b"x")
    _restore(repo, ref)
    assert (repo / "a.txt").read_bytes() == b"v0\n"


def test_repo_without_commits(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_bytes(b"1")
    ref = _save(tmp_path)
    (tmp_path / "a.txt").write_bytes(b"2")
    _restore(tmp_path, ref)
    assert (tmp_path / "a.txt").read_bytes() == b"1"


def test_same_size_edit_in_the_same_second_as_the_checkpoint_is_seen(repo, monkeypatch):
    """Git chỉ so nội dung khi giờ của index không muộn hơn giờ sửa file, nên chép index phải giữ nguyên giờ đó."""
    _git(repo, "config", "core.trustctime", "false")  # ctime không giả được; để git chỉ dựa vào giờ sửa và kích thước
    second = 1_700_000_000
    write_tree = checkpoint._write_tree

    async def in_that_second(cwd, tmp, cached):
        tree = await write_tree(cwd, tmp, cached)
        os.utime(Path(tmp, "index"), (second, second))
        return tree

    def edit(data: bytes) -> None:
        (repo / "a.txt").write_bytes(data)
        os.utime(repo / "a.txt", (second, second))

    monkeypatch.setattr(checkpoint, "_write_tree", in_that_second)
    edit(b"v1\n")
    ref = _save(repo)
    edit(b"v2\n")
    assert _restore(repo, ref)["restored_files"] == ["a.txt"]
    assert (repo / "a.txt").read_bytes() == b"v1\n"


def test_hooks_in_the_repo_never_run(repo):
    hooks = repo / ".husky"
    hooks.mkdir()
    for name in ("post-index-change", "reference-transaction", "post-checkout"):
        (hooks / name).write_bytes(b"#!/bin/sh\necho ran >> ../hook-ran\n")
        (hooks / name).chmod(0o755)
    _git(repo, "config", "core.hooksPath", ".husky")
    ref = _save(repo)
    (repo / "a.txt").write_bytes(b"x")
    _restore(repo, ref)
    asyncio.run(checkpoint.prune(repo, keep=0))
    assert not (repo.parent / "hook-ran").exists() and not (repo / "hook-ran").exists()


def test_hooks_never_run_from_any_server_git_command(repo, monkeypatch):
    """`git diff` / `git status` ghi lại index nên chạy post-index-change; tạo worktree chạy post-checkout."""
    hooks = repo / ".husky"
    hooks.mkdir()
    log = (repo.parent / "hook-ran").as_posix()
    for name in ("post-index-change", "reference-transaction", "post-checkout", "pre-commit", "post-commit"):
        (hooks / name).write_bytes(f"#!/bin/sh\necho {name} >> '{log}'\n".encode())
        (hooks / name).chmod(0o755)
    _git(repo, "add", ".husky")
    _git(repo, "commit", "-qm", "hooks")
    _git(repo, "config", "core.hooksPath", ".husky")
    os.utime(repo / "a.txt", (1, 1))  # index cũ: git diff sẽ ghi lại nó
    subprocess.run(["git", "diff", "HEAD"], cwd=repo, check=True, capture_output=True)
    assert Path(log).exists(), "hook phải chạy được khi gọi git thường, nếu không test này vô nghĩa"
    Path(log).unlink()

    _codex(monkeypatch, [b"1\n", b"2\n", b"3\n"], ["APPROVE"] * 3)
    os.utime(repo / "a.txt", (2, 2))
    assert _team(repo)["status"] == "passed"
    os.utime(repo / "b.txt", (3, 3))
    out = asyncio.run(parallel.run_parallel(repo, [ParallelTask(name="x", plan="p")]))
    assert out["tasks"][0]["status"] == "done" and out["tasks"][0]["commit"]
    asyncio.run(tools.codex_worktree_cleanup(str(repo)))
    assert not Path(log).exists(), Path(log).read_text()


@pytest.mark.parametrize("ref", ["", "HEAD", "--help", "refs/heads/main", "refs/codex-bridge/../heads/main",
                                 "refs/codex-bridge/20260101-000000-abcdef/r1;x", "refs/codex-bridge/20260101-000000-abcdef/r1"])
def test_restore_rejects_other_refs_and_missing_ones(repo, ref):
    before = _files(repo)
    with pytest.raises(ValueError, match="mốc|Mốc"):
        _restore(repo, ref)
    assert _files(repo) == before and _refs(repo) == []


def test_prune_keeps_recent_runs_and_other_refs(repo):
    sha = _git(repo, "rev-parse", "HEAD").strip()
    for i in range(1, 5):
        for name in ("start", "r1"):
            _git(repo, "update-ref", f"refs/codex-bridge/2026010{i}-000000-aaaaaa/{name}", sha)
    _git(repo, "update-ref", "refs/codex-bridge/của-tôi", sha)
    asyncio.run(checkpoint.prune(repo, keep=2))
    assert sorted({r.split("/")[2] for r in _refs(repo)}) == ["20260103-000000-aaaaaa", "20260104-000000-aaaaaa", "của-tôi"]
    assert len(_refs(repo)) == 5


# --- trong codex_run_team --------------------------------------------------------------------------------


def _codex(monkeypatch, versions, verdicts=("APPROVE",)):
    writes, reviews = iter(versions), iter(verdicts)

    async def fake(prompt, cwd, *a, **k):
        report = "## Done\n- ok"
        if prompt.startswith("You are the REVIEWER"):
            report = f"## Issues\n- a.txt:1 {len(str(reviews))} x -> y\nVERDICT: {next(reviews)}"
        else:
            (cwd / "a.txt").write_bytes(next(writes))
        return {"exit_code": 0, "session_id": "s", "codex_report": report, "errors": [], "stderr_tail": ""}

    for mod in (team, parallel):
        monkeypatch.setattr(mod, "codex_exec", fake)


def _team(repo, **kw) -> dict:
    return asyncio.run(team.run_team("g", "p", repo, PASS, write_tests=False, **kw))


def test_team_marks_start_and_every_round(repo, monkeypatch):
    (repo / "b.txt").write_bytes(b"user edit before the run\n")
    _codex(monkeypatch, [b"round 1\n", b"round 2\n"], ["CHANGES_REQUESTED", "APPROVE"])
    state = _state(repo)
    out = _team(repo)
    assert out["status"] == "passed" and _state(repo) == state
    marks = [out["checkpoint_start"], *(r["checkpoint"] for r in out["rounds"])]
    assert [m.rsplit("/", 1)[1] for m in marks] == ["start", "r1", "r2"] and sorted(marks) == sorted(_refs(repo))
    for ref, text in zip(marks, (b"v0\n", b"round 1\n", b"round 2\n")):
        _restore(repo, ref)
        assert (repo / "a.txt").read_bytes() == text and (repo / "b.txt").read_bytes() == b"user edit before the run\n"


def test_reviewer_is_told_which_changes_were_already_there(repo, monkeypatch):
    prompts = []

    def team_run():
        _codex(monkeypatch, [b"1\n"])
        inner = team.codex_exec

        async def spy(prompt, *a, **k):
            prompts.append(prompt)
            return await inner(prompt, *a, **k)

        monkeypatch.setattr(team, "codex_exec", spy)
        return _team(repo)

    team_run()
    assert "## Changed before this task" not in prompts[-1]
    (repo / "b.txt").write_bytes(b"user is editing\n")  # a.txt cũng còn thay đổi của lần chạy trước
    team_run()
    assert "exclude those earlier changes" in prompts[-1] and "\n- a.txt\n- b.txt\n" in prompts[-1]


def test_failed_checkpoint_does_not_stop_the_run(repo, monkeypatch):
    calls = []

    async def broken(*a):
        calls.append(a)
        raise GitError("đĩa đầy")

    monkeypatch.setattr(checkpoint, "save", broken)
    _codex(monkeypatch, [b"1\n"])
    out = _team(repo)
    assert out["status"] == "passed" and "đĩa đầy" in out["checkpoint_error"] and len(calls) == 1
    assert "checkpoint_start" not in out and "checkpoint" not in out["rounds"][0]


def test_too_large_changes_are_not_copied(repo, monkeypatch):
    monkeypatch.setattr(checkpoint, "CHECKPOINT_MAX_MB", 1)
    (repo / "video.bin").write_bytes(b"0" * 2_000_000)
    _codex(monkeypatch, [b"1\n"])
    out = _team(repo)
    assert out["status"] == "passed" and "quá lớn" in out["checkpoint_error"] and _refs(repo) == []


def test_no_checkpoints_without_git_or_in_parallel(repo, tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    _codex(monkeypatch, [b"1\n", b"2\n"], ["APPROVE", "APPROVE"])
    out = _team(plain)
    assert "checkpoint_start" not in out and "checkpoint_error" not in out
    asyncio.run(parallel.run_parallel(repo, [ParallelTask(name="x", plan="p", verify_cmd=PASS)]))
    assert _refs(repo) == []
