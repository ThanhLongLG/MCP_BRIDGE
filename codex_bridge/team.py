"""Vòng lặp nhiều vai: implementer -> (tester) -> kiểm tra -> (reviewer) -> sửa lại, có rào chắn.

Server tự chạy lệnh kiểm tra (không tốn lượt Codex). Reviewer chỉ được gọi khi kiểm tra đã đạt:
test còn fail thì implementer đằng nào cũng phải sửa, review lúc đó tốn lượt mà ít giá trị.
Mỗi vòng tốn tối đa 2 lượt (reviewer + implementer sửa), cộng 1-2 lượt ở đầu (implementer, tester).
Ngân sách `max_codex_calls` tính mọi lượt agent: Codex và agy.

Có `preview_images` thì khi đã đạt, implementer được xem ảnh mà lệnh kiểm tra vừa tạo và sửa hình, rồi kiểm tra lại
từ đầu. Vòng xem hình không trừ vào `max_rounds`; không gửi được ảnh, hoặc lượt xem lỗi mà chưa đổi file nào,
thì bỏ qua: kết quả vẫn là đã đạt.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

from .agy import agy_args, agy_exec
from .codex import check_session_id, codex_exec, model_args, sum_usage, usage_since
from .config import DEFAULT_TIMEOUT, FILES_MAX, REPORT_CHARS, TEAM_MAX_CODEX_CALLS, TEAM_MAX_ROUNDS, TEAM_MAX_SEC
from .git import cap, change_hashes, fingerprint, git_summary, is_git_repo, review_diff, touched
from .roles import (
    IMPLEMENTER,
    REVIEWER,
    TESTER,
    Role,
    AGY_ROLES,
    RoleSetting,
    is_test_path,
    minor_issues,
    pick_engine,
    pick_settings,
    render_review,
    reviewer_approved,
)
from .verify import parse_cmd, run_verify
from . import checkpoint, images, scope, viz
from .workspace import brief, clip, save_log

REVIEW_DIFF_CHARS = 20000
REVIEW_LIST_MAX = 50  # số tên file tối đa liệt kê khi diff không đủ chỗ


def _failure_signature(verify: dict, review: dict | None) -> str:
    """Bỏ số đo thời gian (0.01s, 1.2 sec...) để hai lần lỗi giống nhau cho cùng một chữ ký."""
    text = "" if verify["passed"] else verify["output_tail"]
    text += (review or {}).get("report", "")
    text = re.sub(r"\d+(\.\d+)?\s*(s|sec|ms|seconds)\b", "", text)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _valid_session(session_id: str | None) -> bool:
    """conversation_id của agy sẽ vào argv ở vòng sau: không hợp lệ thì coi như không có phiên."""
    try:
        check_session_id(session_id or "")
        return True
    except ValueError:
        return False


def _schema_rejected(res: dict) -> bool:
    """Codex bản cũ không có --output-schema, hoặc model / nhà cung cấp không nhận schema."""
    return res["exit_code"] != 0 and "schema" in " ".join([res["stderr_tail"], *res["errors"]]).lower()


def check_settings(model: str | None, effort: str | None, role_settings: dict | None) -> None:
    """Báo lỗi sớm nếu mức suy luận không hợp lệ, thay vì giữa vòng lặp."""
    unknown = set(role_settings or {}) - {"implementer", "tester", "reviewer"}
    if unknown:
        raise ValueError(f"Vai không tồn tại trong role_settings: {sorted(unknown)}")
    for name in ("implementer", "tester", "reviewer"):
        settings = pick_settings(name, role_settings, model, effort)
        if pick_engine(name, role_settings) == "agy":
            if name not in AGY_ROLES:
                raise ValueError(f'engine="agy" chỉ dùng được cho vai {sorted(AGY_ROLES)}, không cho {name} (tester cần chạy test).')
            agy_args(*settings)
        # Vẫn kiểm tra cài đặt Codex chung: agy lỗi thì vai đó quay về Codex.
        model_args(*pick_settings(name, None, model, effort))
        if pick_engine(name, role_settings) == "codex":
            model_args(*settings)


async def run_team(
    goal: str,
    plan: str,
    cwd: Path,
    verify_cmd: str,
    quick_verify_cmd: str | None = None,
    write_tests: bool = True,
    review: bool = True,
    max_rounds: int = TEAM_MAX_ROUNDS,
    max_codex_calls: int = TEAM_MAX_CODEX_CALLS,
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
    reasoning_effort: str | None = None,
    role_settings: dict[str, RoleSetting] | None = None,
    plan_root: Path | None = None,
    allowed_paths: list[str] | None = None,
    checkpoints: bool = True,
    preview_images: list[str] | None = None,
    visual_rounds: int = 1,
) -> dict:
    """`plan_root`: dự án có trang plan-view để ghi file Codex sửa (mặc định `cwd`; worktree thì là repo chính).
    `checkpoints`: chụp thư mục trước khi chạy và ở mỗi vòng (xem checkpoint.py).
    `preview_images`: ảnh do lệnh kiểm tra tạo ra, cho implementer xem tối đa `visual_rounds` lần."""
    # Kiểm tra lệnh và mức suy luận trước khi tốn lượt Codex nào.
    check_settings(model, reasoning_effort, role_settings)
    parse_cmd(verify_cmd)
    if quick_verify_cmd:
        parse_cmd(quick_verify_cmd)
    allowed = await scope.prepare(cwd, allowed_paths)
    preview = images.normalize(cwd, preview_images)

    t0 = time.monotonic()
    task = f"## Goal\n{goal}\n\n## Plan\n{plan}{scope.rule(allowed)}\n"
    view_root = plan_root or cwd
    run_id = await viz.run_start(view_root, "codex_run_team", goal, plan)

    async def show(key: str, title: str, state: str, detail: str = "", **extra) -> None:
        await viz.run_event(view_root, run_id, key, title, state, detail, round=len(out["rounds"]), **extra)
    git = await is_git_repo(cwd)
    out: dict = {
        "status": "running",
        "codex_calls": 0,
        "sessions": {},
        "steps": [],
        "rounds": [],
        "plan_log": save_log(cwd, "team-plan", f"{task}\n## Verify\n{verify_cmd}\n"),
    }
    if not git:
        out["note"] = "Không phải git repo: không phát hiện được 'bị kẹt' và không kiểm tra được tester sửa file nào."

    marks = checkpoint.new_run()

    async def mark(name: str) -> dict[str, str]:
        """{"checkpoint": ref}, hoặc rỗng. Không chụp được thì ghi lý do rồi chạy tiếp: mốc chỉ là phần phụ."""
        if not (git and checkpoints) or "checkpoint_error" in out:
            return {}
        try:
            await checkpoint.save(cwd, f"{marks}/{name}")
            return {"checkpoint": f"{marks}/{name}"}
        except Exception as e:  # noqa: BLE001
            out["checkpoint_error"] = f"Không lưu được mốc {name}: {e}"[:400]
            return {}

    def budget_reason() -> str | None:
        if out["codex_calls"] + out.get("agy_calls", 0) >= max_codex_calls:
            return "codex_budget_exhausted"
        if time.monotonic() - t0 > TEAM_MAX_SEC:
            return "time_budget_exhausted"
        return None

    seen_usage: dict[str | None, dict[str, int]] = {}  # số token cộng dồn mới nhất của từng phiên Codex

    def record(role: Role, res: dict, engine: str) -> dict[str, int] | None:
        """Thêm một bước vào kết quả; trả số token của riêng lượt đó (None nếu không biết)."""
        log = save_log(cwd, f"{role.name}-{engine}-report" if engine != "codex" else f"{role.name}-report",
                       res["codex_report"])
        usage = None
        if total := res.get("session_usage"):  # cộng dồn cả phiên: lấy phần của riêng lượt này
            usage = usage_since(total, seen_usage.get(res["session_id"]))
            seen_usage[res["session_id"]] = total
            out["usage"] = sum_usage([out.get("usage"), usage])
        out["steps"].append(
            {
                "role": role.name,
                **({"engine": engine} if engine != "codex" else {}),
                "exit_code": res["exit_code"],
                **({"usage": usage} if usage else {}),
                "report": clip(res["codex_report"], REPORT_CHARS),
                "report_log": log,
                **({"errors": res["errors"]} if res["errors"] else {}),
                **({"stderr_tail": res["stderr_tail"]} if res["stderr_tail"] else {}),
            }
        )
        return usage

    agy_off: set[str] = set()  # vai đã lỗi khi chạy agy: các lượt sau dùng Codex

    schema_off = False  # Codex từ chối schema một lần: các vòng sau dùng luôn dạng văn bản

    async def codex_turn(role: Role, prompt: str, model: str | None, effort: str | None, resume: str | None, extra: dict) -> dict:
        """Một lượt Codex. Vai có schema thì xin JSON rồi đổi về dạng văn bản chung; bị từ chối thì hỏi lại bằng văn bản."""
        nonlocal schema_off
        if role.schema and not schema_off:
            res = await codex_exec(role.schema_header + prompt.removeprefix(role.header), cwd, role.sandbox, model,
                                   timeout_sec, resume_session=resume, effort=effort, schema=role.schema, **extra)
            if not _schema_rejected(res):
                return {**res, "codex_report": render_review(res["codex_report"])}
            schema_off = True  # bị từ chối trước khi model chạy nên không tính là một lượt
        return await codex_exec(prompt, cwd, role.sandbox, model, timeout_sec, resume_session=resume, effort=effort, **extra)

    async def call(role: Role, prompt: str, resume: str | None = None, **extra) -> dict | None:
        """Như `run_role`, thêm kiểm tra allowed_paths: vai sửa ra ngoài phạm vi thì dừng, không tự hoàn tác.
        `extra`: tham số thêm cho codex_exec / agy_exec (`images`)."""
        if not allowed or role.sandbox != "workspace-write":
            return await run_role(role, prompt, resume, **extra)
        before = await change_hashes(cwd)
        res = await run_role(role, prompt, resume, **extra)
        bad = scope.outside(allowed, touched(before, await change_hashes(cwd)), tests_ok=role is TESTER)
        if not bad:
            return res
        out.update(cap("outside_files", bad))
        if res is not None:  # vai đã lỗi vì lý do khác thì giữ status đó
            out["status"] = "outside_allowed_paths"
        return None

    async def run_role(role: Role, prompt: str, resume: str | None = None, **extra) -> dict | None:
        """Gọi Codex/agy cho một vai. Trả None (và đặt status) nếu hết ngân sách hoặc Codex lỗi."""
        reason = budget_reason()
        if reason:
            out["status"] = reason
            return None
        m, e = pick_settings(role.name, role_settings, model, reasoning_effort)
        key = f"r{len(out['rounds'])}-{role.name}"
        writes = role.sandbox == "workspace-write"
        label = f"{role.name} · vòng {len(out['rounds'])}" if out["rounds"] else role.name
        if pick_engine(role.name, role_settings) == "agy" and role.name not in agy_off:
            before = await viz.snapshot(cwd) if writes else None
            await show(key, f"{role.name} (agy)", "running")
            res = await agy_exec(prompt, cwd, m, timeout_sec, effort=e, writes=writes, resume=resume, **extra)
            out["agy_calls"] = out.get("agy_calls", 0) + 1
            record(role, res, "agy")
            if writes and (page := await viz.record(cwd, before, res["codex_report"], f"{label} (agy)", plan_root)):
                out["plan_view"] = page
            await show(key, f"{role.name} (agy)", "ok" if res["exit_code"] == 0 else "warn",
                       clip(res["codex_report"], viz.DETAIL_MAX))
            if res["exit_code"] == 0:
                if writes and _valid_session(res.get("session_id")):
                    out["sessions"].setdefault(role.name, res["session_id"])
                return res
            if reason := budget_reason():  # lượt agy vừa rồi là lượt cuối được phép
                out["status"] = reason
                return None
            # agy lỗi (chưa cài, hết hạn mức...): vai này dùng Codex với cài đặt chung từ đây về sau.
            out["steps"][-1]["fallback"] = "agy lỗi, chuyển sang Codex"
            agy_off.add(role.name)
            m, e = pick_settings(role.name, None, model, reasoning_effort)
            if resume:  # Codex không nối được phiên agy: mở phiên mới, gửi lại cả goal/plan.
                out["sessions"].pop(role.name, None)
                resume, prompt = None, f"{role.header}{task}\n{prompt}"
        before = await viz.snapshot(cwd) if writes else None
        await show(key, role.name, "running")
        async with viz.live(view_root, run_id, key):
            res = await codex_turn(role, prompt, m, e, resume, extra)
        out["codex_calls"] += 1
        if res.get("session_id"):
            out["sessions"].setdefault(role.name, res["session_id"])
        usage = record(role, res, "codex")
        await show(key, role.name, "ok" if res["exit_code"] == 0 else "fail", clip(res["codex_report"], viz.DETAIL_MAX),
                   **({"usage": usage} if usage else {}))
        if writes:
            if page := await viz.record(cwd, before, res["codex_report"], label, plan_root):
                out["plan_view"] = page
        if res["exit_code"] != 0:
            out["status"] = f"{role.name}_failed"
            return None
        return res

    async def look(rnd: dict, since: float) -> bool | None:
        """Cho implementer xem ảnh vừa render rồi sửa. True: có sửa, cần kiểm tra lại; False: không sửa hoặc
        không xem được (lý do ở `skipped`), coi như xong; None: lượt đó lỗi khi đã sửa file, `status` đã được đặt."""
        resume = out["sessions"].get("implementer")
        skipped = images.problem(cwd, preview, newer_than=since) or budget_reason() or (None if resume else "no_session_id")
        if skipped:
            rnd["look"] = {"skipped": skipped}
            return False
        before = await fingerprint(cwd) if git else None
        prompt = images.LOOK_PROMPT.format(names=", ".join(preview))
        res = await call(IMPLEMENTER, prompt, resume=resume, images=preview)
        changed = not git or await fingerprint(cwd) != before
        step = len(out["steps"]) - 1
        if res is not None:
            rnd["look"] = {"changed": changed, "step": step}
            return changed
        if changed:  # sửa dở (hoặc không có git để biết): bản này chưa được kiểm tra lại
            rnd["look"] = {"changed": changed, "failed": out["status"], "step": step}
            return None
        # Lượt xem lỗi mà chưa đổi file nào: bản đã đạt vẫn còn nguyên.
        rnd["look"] = {"skipped": out["status"], "step": step}
        out["status"] = "running"
        return False

    async def finish() -> dict:
        # Chỉ giữ output kiểm tra của vòng cuối; các vòng trước còn đường dẫn `log` (đỡ tốn ngữ cảnh).
        verifies = [r["verify"] for r in out["rounds"] if "verify" in r]
        for v in verifies[:-1]:
            v.pop("output_tail", None)
        # Chỉ bước cuối và lần review cuối giữ báo cáo; bước khác chỉ còn `brief` + `report_log`.
        steps = out["steps"]
        keep = {len(steps) - 1}
        keep.update([i for i, s in enumerate(steps) if s["role"] == "reviewer"][-1:])
        for i, s in enumerate(steps):
            if i not in keep and "report" in s:
                s["brief"] = brief(s.pop("report"))
        if git:
            out.update(await git_summary(cwd))
        out["elapsed_sec"] = round(time.monotonic() - t0)
        await viz.run_end(view_root, run_id, out["status"], codex_calls=out["codex_calls"],
                          elapsed_sec=out["elapsed_sec"], **{k: out[k] for k in ("usage", "error") if k in out})
        return out

    async def body() -> dict:
        """Các bước 1-4; tách ra để lỗi văng giữa chừng vẫn đóng lần chạy trên trang."""
        # File người dùng đang sửa dở từ trước: reviewer cũng thấy trong diff, phải nói để khỏi bắt Codex bỏ đi.
        already = sorted(await change_hashes(cwd)) if git else []
        if start := (await mark("start")).get("checkpoint"):
            out["checkpoint_start"] = start
            try:
                await checkpoint.prune(cwd)
            except Exception:  # noqa: BLE001 - dọn mốc cũ không quan trọng bằng việc đang giao
                pass

        # 1. Implementer làm theo plan.
        if await call(IMPLEMENTER, IMPLEMENTER.header + task) is None:
            return await finish()

        # 2. Tester chỉ viết test; sửa file nguồn là dừng ngay.
        if write_tests:
            before = await change_hashes(cwd) if git else {}
            changed = ", ".join(list(before)[:FILES_MAX]) or "(unknown)"
            if len(before) > FILES_MAX:
                changed += f", ... and {len(before) - FILES_MAX} more"
            # Không gửi báo cáo của implementer: tester phải suy ra kết quả đúng từ plan, không theo cách code đã viết.
            prompt = f"{TESTER.header}\n{task}\n## Files changed by the implementer\n{changed}\n"
            if await call(TESTER, prompt) is None:
                return await finish()
            if git:
                source = [p for p in touched(before, await change_hashes(cwd)) if not is_test_path(p)]
                if source:
                    out["status"] = "tester_touched_source"
                    out.update(cap("tester_source_files", source))
                    return await finish()

        # 3. Vòng lặp: kiểm tra -> review -> sửa.
        last_fp, last_sig = None, None
        looks_left = visual_rounds if preview else 0
        last_round = max_rounds
        for r in range(1, max_rounds + looks_left + 1):
            rnd: dict = {"round": r}
            out["rounds"].append(rnd)
            if git:
                fp = await fingerprint(cwd)
                if fp == last_fp:
                    out["status"] = "stuck_no_changes"
                    break
                last_fp = fp
                rnd.update(await mark(f"r{r}"))

            await show(f"r{r}-verify", "test", "running", cmd=quick_verify_cmd or verify_cmd)
            since = time.time() - 2  # trừ hao: đồng hồ của ổ đĩa có thể làm tròn tới 2 giây
            v = await run_verify(quick_verify_cmd or verify_cmd, cwd, label=f"verify-r{r}")
            rnd["verify"] = v
            await show(f"r{r}-verify", "test", "warn" if v["timed_out"] else "ok" if v["passed"] else "fail",
                       v["output_tail"], cmd=v["cmd"])
            if v["timed_out"]:
                out["status"] = "verify_timeout"
                break

            rv = None
            if review and v["passed"]:
                d = await review_diff(cwd, REVIEW_DIFF_CHARS) if git else {}
                prompt = (
                    f"{REVIEWER.header}\n{task}\n## Verification\n`{v['cmd']}` -> "
                    f"{'PASSED' if v['passed'] else 'FAILED'}\n```\n{v['output_tail']}\n```\n"
                )
                if git:
                    prompt += f"\n## Diff against HEAD, new files included\n```diff\n{d['diff']}\n```\n"
                if already:
                    more = f"\n- ... and {len(already) - REVIEW_LIST_MAX} more" if len(already) > REVIEW_LIST_MAX else ""
                    prompt += (
                        "\n## Changed before this task\nThe user already had uncommitted changes in these files when the task "
                        "started, and the diff includes them. Never ask to remove, revert or exclude those earlier changes. "
                        "Still report bugs in what the task itself changed there:\n- "
                        + "\n- ".join(already[:REVIEW_LIST_MAX]) + more + "\n"
                    )
                omitted = d.get("omitted", [])
                if omitted:
                    more = f"\n- ... and {len(omitted) - REVIEW_LIST_MAX} more" if len(omitted) > REVIEW_LIST_MAX else ""
                    prompt += (
                        "\n## INCOMPLETE DIFF\nThe diff above is too long, so these changed files are missing from it or "
                        "cut short. Open and review them in the working directory before you give a verdict:\n- "
                        + "\n- ".join(omitted[:REVIEW_LIST_MAX]) + more + "\n"
                    )
                res = await call(REVIEWER, prompt)
                if res is None:
                    break
                rv = {"approved": reviewer_approved(res["codex_report"]), "report": res["codex_report"]}
                verdict = {True: "APPROVE", False: "REQUEST_CHANGES", None: "không có VERDICT"}[rv["approved"]]
                await show(f"r{r}-reviewer", "reviewer", {True: "ok", False: "fail", None: "warn"}[rv["approved"]],
                           res["codex_report"], verdict=verdict)
                # Báo cáo reviewer đã có trong `steps`; ở đây chỉ ghi kết luận để khỏi trả về hai lần.
                rnd["review"] = {"approved": rv["approved"], "step": len(out["steps"]) - 1}
                if minor := minor_issues(rv["report"]):
                    rnd["review"]["minor_issues"] = minor
                if omitted:  # reviewer phải tự mở các file này: Claude nên tự xem lại chúng
                    rnd["review"].update(diff_omitted=omitted[:REVIEW_LIST_MAX], diff_omitted_count=len(omitted))

            if v["passed"] and (rv is None or rv["approved"] is True):
                if looks_left:
                    looks_left -= 1
                    last_round += 1
                    changed = await look(rnd, since)
                    if changed is None:
                        break
                    if changed:
                        last_sig = None
                        continue
                out["status"] = "passed"
                break
            if r == last_round:
                out["status"] = "max_rounds_reached"
                break
            sig = _failure_signature(v, rv)
            if sig == last_sig:
                out["status"] = "stuck_same_failure"
                break
            last_sig = sig

            resume = out["sessions"].get("implementer")
            if not resume:
                out["status"] = "no_session_id"
                break
            feedback = "The planner ran checks on your work. Fix the problems below, change nothing else, "
            feedback += "then reply with the same 4-section report.\n"
            if not v["passed"]:
                feedback += f"\n## Verification failed: `{v['cmd']}` (exit {v['exit_code']})\n```\n{v['output_tail']}\n```\n"
            if rv and rv["approved"] is not True:
                feedback += f"\n## Reviewer\n{rv['report']}\n"
                if minor_issues(rv["report"]):
                    feedback += "([minor] issues are optional: fix one only if the change is tiny and clearly safe.)\n"
                if rv["approved"] is None:
                    feedback += "(The reviewer gave no VERDICT line; address the issues it lists.)\n"
            if await call(IMPLEMENTER, feedback, resume=resume) is None:
                break

        # 4. Đã đạt bằng lệnh nhanh -> chạy lệnh đầy đủ một lần ở cuối.
        if out["status"] == "passed" and quick_verify_cmd and quick_verify_cmd != verify_cmd:
            await show("final-verify", "test đầy đủ", "running", cmd=verify_cmd)
            final = await run_verify(verify_cmd, cwd, label="verify-final")
            out["final_verify"] = final
            await show("final-verify", "test đầy đủ", "ok" if final["passed"] else "fail", final["output_tail"], cmd=verify_cmd)
            if not final["passed"]:
                out["status"] = "final_verify_failed"

        return await finish()

    try:
        try:
            return await body()
        except Exception as e:
            if not out["steps"]:  # chưa agent nào chạy xong: không có gì để giữ, báo lỗi thẳng
                raise
            # Đã có báo cáo của agent (tốn lượt): trả về kèm lỗi thay vì mất hết.
            out.update(status="error", error=f"{type(e).__name__}: {e}"[:500])
            return await finish()
    except BaseException as e:
        await viz.run_abort(view_root, run_id, e)
        raise
