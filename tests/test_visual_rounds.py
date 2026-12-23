"""Test vòng xem hình của codex_run_team (`preview_images`) bằng Codex/agy giả."""

from __future__ import annotations

import os

import pytest

from codex_bridge import images, team
from codex_bridge.roles import RoleSetting
from tests.test_agy import FakeAgy, _ok
from tests.test_team import BUG, FIXED, PY, WRONG, FakeCodex, noop, repo, run, verdict, write  # noqa: F401

SHEET = ["out/sheet.png"]
RENDER = f"{PY} render.py"


@pytest.fixture
def scene(repo):  # noqa: F811
    """`render.py` = lệnh kiểm tra tạo ảnh mỗi lần chạy, như một script render thật; out/ bị gitignore."""
    (repo / ".gitignore").write_text("out/\n.codex-bridge/\n")
    (repo / "render.py").write_text(
        "import os, sys\nfrom tinh import cong\nos.makedirs('out', exist_ok=True)\n"
        "open('out/sheet.png', 'wb').write(b'png')\nsys.exit(0 if cong(2, 3) == 5 else 1)\n"
    )
    return repo


class SeeingCodex(FakeCodex):
    """FakeCodex ghi thêm ảnh và prompt nhận được."""

    def __init__(self, cwd, **queues):
        super().__init__(cwd, **queues)
        self.seen = []

    async def __call__(self, prompt, *a, images=None, **kw):
        self.seen.append((images, prompt))
        return await super().__call__(prompt, *a, **kw)


def go(fake, monkeypatch, cwd, **kw):
    kw = {"verify_cmd": RENDER, "write_tests": False, "review": False, "preview_images": SHEET, **kw}
    return run(fake, monkeypatch, cwd, **kw)


def test_implementer_sees_the_render_and_result_is_checked_again(scene, monkeypatch):
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED), write("mau.txt", "do")])
    out = go(fake, monkeypatch, scene)
    assert out["status"] == "passed" and out["codex_calls"] == 2
    assert [i for i, _ in fake.seen] == [None, SHEET]
    assert fake.seen[1][1] == images.LOOK_PROMPT.format(names=SHEET[0])
    assert fake.calls[1] == ("implementer", "workspace-write", "implementer-session")
    assert out["rounds"][0]["look"] == {"changed": True, "step": 1}
    assert out["rounds"][1]["verify"]["passed"] and "look" not in out["rounds"][1]


def test_nothing_to_improve_ends_without_another_round(scene, monkeypatch):
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED), noop])
    out = go(fake, monkeypatch, scene, visual_rounds=2)
    assert out["status"] == "passed" and len(out["rounds"]) == 1
    assert out["rounds"][0]["look"]["changed"] is False


def test_visual_rounds_do_not_use_up_max_rounds(scene, monkeypatch):
    # max_rounds=1: vòng xem hình vẫn chạy, và làm hỏng thì không được sửa thêm ngoài giới hạn.
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED), write("tinh.py", WRONG)])
    out = go(fake, monkeypatch, scene, max_rounds=1)
    assert out["status"] == "max_rounds_reached" and out["codex_calls"] == 2
    assert out["rounds"][0]["checkpoint"]  # bản đạt trước khi sửa hình vẫn quay lại được


def test_visual_change_that_breaks_the_check_is_fixed(scene, monkeypatch):
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED), write("tinh.py", BUG), write("tinh.py", FIXED)])
    out = go(fake, monkeypatch, scene)
    assert out["status"] == "passed" and out["codex_calls"] == 3
    assert "Verification failed" in fake.seen[2][1] and fake.seen[2][0] is None


def test_looks_at_most_visual_rounds_times(scene, monkeypatch):
    acts = [write("tinh.py", FIXED), write("mau.txt", "1"), write("mau.txt", "2"), write("mau.txt", "3")]
    fake = SeeingCodex(scene, implementer=acts)
    out = go(fake, monkeypatch, scene, visual_rounds=2)
    assert out["status"] == "passed" and out["codex_calls"] == 3
    assert [bool(r.get("look")) for r in out["rounds"]] == [True, True, False]


def test_reviewer_approves_before_the_look_and_again_after_it(scene, monkeypatch):
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED), write("mau.txt", "do")],
                       reviewer=[verdict("APPROVE"), verdict("APPROVE")])
    out = go(fake, monkeypatch, scene, review=True)
    assert out["status"] == "passed"
    assert [c[0] for c in fake.calls] == ["implementer", "reviewer", "implementer", "reviewer"]


@pytest.mark.parametrize("kind", ["missing", "stale"])
def test_unusable_image_is_skipped_and_work_still_passes(scene, monkeypatch, kind):
    path = scene / "out" / "cu.png"
    if kind == "stale":  # ảnh của lần chạy trước: không được cho agent xem như kết quả mới
        path.parent.mkdir()
        path.write_bytes(b"png")
        os.utime(path, (1_000_000_000, 1_000_000_000))
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED)])
    out = go(fake, monkeypatch, scene, preview_images=["out/cu.png"])
    assert out["status"] == "passed" and out["codex_calls"] == 1
    assert "out/cu.png" in out["rounds"][0]["look"]["skipped"]


def test_no_budget_left_keeps_the_passed_status(scene, monkeypatch):
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED)])
    out = go(fake, monkeypatch, scene, max_codex_calls=1)
    assert out["status"] == "passed"
    assert out["rounds"][0]["look"] == {"skipped": "codex_budget_exhausted"}


class LookFails(SeeingCodex):
    """Codex lỗi (mất mạng, hết hạn mức, ảnh hỏng...) đúng ở lượt có ảnh."""

    async def __call__(self, prompt, *a, images=None, **kw):
        res = await super().__call__(prompt, *a, images=images, **kw)
        return {**res, "exit_code": 1, "errors": ["lỗi"]} if images else res


def test_failed_look_that_changed_nothing_keeps_the_passed_status(scene, monkeypatch):
    fake = LookFails(scene, implementer=[write("tinh.py", FIXED), noop])
    out = go(fake, monkeypatch, scene, visual_rounds=2)
    assert out["status"] == "passed" and out["codex_calls"] == 2 and len(out["rounds"]) == 1
    assert out["rounds"][0]["look"] == {"skipped": "implementer_failed", "step": 1}
    assert out["steps"][1]["errors"] == ["lỗi"]


def test_failed_look_that_left_edits_is_reported(scene, monkeypatch):
    # Sửa dở rồi lỗi: bản này chưa được kiểm tra lại, không được báo là đạt.
    fake = LookFails(scene, implementer=[write("tinh.py", FIXED), write("tinh.py", BUG)])
    out = go(fake, monkeypatch, scene)
    assert out["status"] == "implementer_failed"
    assert out["rounds"][0]["look"] == {"changed": True, "failed": "implementer_failed", "step": 1}


def test_look_outside_allowed_paths_is_still_reported(scene, monkeypatch):
    fake = SeeingCodex(scene, implementer=[write("tinh.py", FIXED), write("mau.txt", "do")])
    out = go(fake, monkeypatch, scene, allowed_paths=["tinh.py"])
    assert out["status"] == "outside_allowed_paths" and out["outside_files"] == ["mau.txt"]
    assert out["rounds"][0]["look"]["failed"] == "outside_allowed_paths"


def test_bad_preview_path_fails_before_any_call(scene, monkeypatch):
    fake = SeeingCodex(scene, implementer=[])
    with pytest.raises(ValueError, match="working_dir"):
        go(fake, monkeypatch, scene, preview_images=["../ngoai.png"])
    assert fake.calls == []


class SeeingAgy(FakeAgy):
    async def __call__(self, *a, images=None, **kw):
        self.seen = [*getattr(self, "seen", []), images]
        return await super().__call__(*a, **kw)


def _agy_edit(name, text):
    def act(cwd):
        (cwd / name).write_text(text)
        return _ok("## Done\n- ok")

    return act


def test_gemini_implementer_looks_in_its_own_session(scene, monkeypatch):
    gem = SeeingAgy(_agy_edit("tinh.py", FIXED), _agy_edit("mau.txt", "do"))
    monkeypatch.setattr(team, "agy_exec", gem)
    fake = SeeingCodex(scene, implementer=[])
    out = go(fake, monkeypatch, scene, role_settings={"implementer": RoleSetting(engine="agy")})
    assert out["status"] == "passed" and out["codex_calls"] == 0 and out["agy_calls"] == 2
    assert gem.seen == [None, SHEET] and gem.calls == [(True, None), (True, "conv")]


def test_codex_gets_the_images_when_gemini_fails_while_looking(scene, monkeypatch):
    broken = {"exit_code": 1, "session_id": None, "codex_report": "", "errors": ["quota"], "stderr_tail": ""}
    monkeypatch.setattr(team, "agy_exec", SeeingAgy(_agy_edit("tinh.py", FIXED), broken))
    fake = SeeingCodex(scene, implementer=[write("mau.txt", "do")])
    out = go(fake, monkeypatch, scene, role_settings={"implementer": RoleSetting(engine="agy")})
    assert out["status"] == "passed"
    seen, prompt = fake.seen[0]
    assert seen == SHEET and "1. return a + b" in prompt and prompt.endswith(images.LOOK_PROMPT.format(names=SHEET[0]))
