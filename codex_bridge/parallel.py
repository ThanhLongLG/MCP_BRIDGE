"""Chạy nhiều việc song song, mỗi việc trong một git worktree + nhánh `codex/<tên>` riêng.

Server không bao giờ merge: chỉ commit kết quả lên nhánh riêng để Claude/người dùng review.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from pathlib import Path

from pydantic import BaseModel, Field

from . import worktree as wt
from .agy import agy_exec
from .codex import codex_exec, sum_usage
from .config import DEFAULT_TIMEOUT, FILES_MAX, LOG_DIR_NAME, MAX_PARALLEL, MAX_PARALLEL_TASKS, PLAN_HEADER
from .git import branch_files, cap, changed_paths
from .team import check_settings, run_team
from .verify import parse_cmd
from .redact import redact
from .roles import RoleSetting, pick_engine, pick_settings
from . import scope, viz
from .workspace import brief, clip, save_log


class ParallelTask(BaseModel):
    name: str = Field(description="Tên ngắn, duy nhất; thành tên nhánh codex/<tên> và tên thư mục worktree.")
    plan: str = Field(description="Plan đầy đủ cho việc này (mục tiêu, bối cảnh, các bước, tiêu chí xong).")
    goal: str = Field("", description="Mục tiêu 1 câu (dùng khi có verify_cmd). Để trống = dùng name.")
    verify_cmd: str | None = Field(
        None, description="Có lệnh kiểm tra thì việc chạy bằng nhóm vai (như codex_run_team); không có thì một lượt "
        "implementer (Codex, hoặc agy nếu role_settings chọn engine=agy cho implementer)."
    )
    quick_verify_cmd: str | None = None
    allowed_paths: list[str] | None = Field(
        None, description="File/thư mục (theo working_dir) việc này được sửa; sửa ra ngoài thì status = outside_allowed_paths. "
        "Nên đặt để các việc không giẫm lên nhau."
    )


async def _single(
    t: ParallelTask,
    work: Path,
    cwd: Path,
    model: str | None,
    effort: str | None,
    role_settings: dict | None,
    timeout_sec: int,
    item: dict,
) -> dict:
    """Việc không có verify_cmd: một lượt implementer. engine=agy thì agy sửa file, lỗi thì chuyển Codex.

    `work`: nơi agent chạy (trong worktree). `cwd`: working_dir của người dùng, nơi có trang plan-view.
    Ghi số lượt (`codex_calls`, `agy_calls`), `engine` và `fallback` vào `item`.
    """
    prompt = PLAN_HEADER + t.plan + scope.rule(scope.normalize(t.allowed_paths))
    before = await viz.snapshot(work)
    item["codex_calls"] = 0
    if pick_engine("implementer", role_settings) == "agy":
        m, e = pick_settings("implementer", role_settings, model, effort)
        res = await agy_exec(prompt, work, m, timeout_sec, effort=e, writes=True)
        item.update(agy_calls=1, engine="agy")
        if res["exit_code"] == 0:
            await viz.record(work, before, res["codex_report"], f"việc {t.name} (agy)", plan_root=cwd)
            return res
        # agy lỗi: chạy Codex với cài đặt chung (model agy không được đưa sang Codex).
        item.update(fallback="agy lỗi, chuyển sang Codex", agy_errors=res["errors"])
        before = await viz.snapshot(work)
    codex_settings = role_settings if pick_engine("implementer", role_settings) == "codex" else None
    m, e = pick_settings("implementer", codex_settings, model, effort)
    res = await codex_exec(prompt, work, "workspace-write", m, timeout_sec, effort=e)
    item["codex_calls"] = 1
    if usage := res.get("session_usage"):  # phiên mới, một lượt: số của phiên cũng là số của việc này
        item["usage"] = usage
    # Ghi trước khi commit: sau commit diff so với HEAD sẽ rỗng.
    await viz.record(work, before, res["codex_report"], f"việc {t.name}", plan_root=cwd)
    return res


async def run_parallel(
    cwd: Path,
    tasks: list[ParallelTask],
    max_parallel: int = MAX_PARALLEL,
    commit: bool = True,
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
    reasoning_effort: str | None = None,
    role_settings: dict[str, RoleSetting] | None = None,
) -> dict:
    if not tasks:
        raise ValueError("Cần ít nhất một việc.")
    if len(tasks) > MAX_PARALLEL_TASKS:
        raise ValueError(f"Tối đa {MAX_PARALLEL_TASKS} việc mỗi lần gọi; chia thành nhiều đợt.")
    slugs = [wt.slug(t.name) for t in tasks]
    if len(set(slugs)) != len(slugs):
        raise ValueError(f"Tên việc bị trùng sau khi chuẩn hoá: {slugs}")
    check_settings(model, reasoning_effort, role_settings)
    for t in tasks:  # kiểm tra lệnh trước khi tạo worktree hay tốn lượt Codex
        for c in (t.verify_cmd, t.quick_verify_cmd):
            if c:
                parse_cmd(c)
    scopes = {t.name: scope.normalize(t.allowed_paths) for t in tasks}

    repo = await wt.repo_root(cwd)
    base = await wt.head_commit(repo)
    # working_dir là thư mục con (vd. backend/): agent và verify_cmd chạy ở đúng thư mục con đó của worktree.
    sub = cwd.resolve().relative_to(repo)
    if sub.parts and not await wt.has_dir(repo, base, sub.as_posix()):
        raise ValueError(f"Thư mục {sub.as_posix()} chưa có trong commit cuối nên worktree sẽ không có nó: hãy commit trước.")
    warnings = [
        f"allowed_paths của {a!r} và {b!r} trùng nhau: hai việc có thể cùng sửa một file."
        for a, b in itertools.combinations(scopes, 2) if scope.overlap(scopes[a], scopes[b])
    ]
    if await changed_paths(repo):
        warnings.append(
            "Thư mục chính có thay đổi chưa commit: các worktree tạo từ HEAD nên KHÔNG có những thay đổi đó."
        )

    # Tạo worktree tuần tự (git khoá metadata); lỗi ở giữa thì dọn những cái đã tạo.
    made: list[tuple[ParallelTask, Path, str]] = []
    try:
        for t in tasks:
            path, branch = await wt.create(repo, t.name, base)
            made.append((t, path, branch))
    except BaseException:  # bỏ cả nhánh vừa tạo, nếu không lần gọi lại sẽ báo "Nhánh đã tồn tại"
        for _, path, branch in made:
            await wt.discard(repo, path, branch)
        raise

    sem = asyncio.Semaphore(max(1, max_parallel))
    t0 = time.monotonic()
    run_id = await viz.run_start(cwd, "codex_run_parallel", f"{len(tasks)} việc song song")
    for t, _, branch in made:  # việc chưa tới lượt (vượt max_parallel) hiện "đang chờ"
        await viz.run_event(cwd, run_id, f"task-{wt.slug(t.name)}", t.name, "wait", branch=branch,
                            task=clip(redact(t.plan), viz.TASK_MAX))

    async def one(t: ParallelTask, path: Path, branch: str) -> dict:
        item = {"name": t.name, "branch": branch, "worktree": str(path)}
        key = f"task-{wt.slug(t.name)}"
        work = path / sub
        async with sem:
            started = time.monotonic()
            await viz.run_event(cwd, run_id, key, t.name, "running", branch=branch)
            try:
                if t.verify_cmd:
                    res = await run_team(
                        t.goal or t.name,
                        t.plan,
                        work,
                        t.verify_cmd,
                        quick_verify_cmd=t.quick_verify_cmd,
                        model=model,
                        timeout_sec=timeout_sec,
                        reasoning_effort=reasoning_effort,
                        role_settings=role_settings,
                        plan_root=cwd,
                        allowed_paths=scopes[t.name],
                        checkpoints=False,  # việc này có worktree và nhánh riêng, bỏ cả nhánh là xong
                    )
                    item.update(
                        status=res["status"],
                        codex_calls=res["codex_calls"],
                        **({"agy_calls": res["agy_calls"]} if res.get("agy_calls") else {}),
                        **({"usage": res["usage"]} if res.get("usage") else {}),
                        report=(res["steps"][-1].get("report", "") if res["steps"] else ""),
                        rounds=len(res["rounds"]),
                        **({"error": res["error"]} if "error" in res else {}),
                    )
                else:
                    async with viz.live(cwd, run_id, key):
                        res = await scope.guard(work, scopes[t.name], lambda: _single(
                            t, work, cwd, model, reasoning_effort, role_settings, timeout_sec, item))
                    item.update(
                        status="codex_failed" if res["exit_code"] != 0
                        else "outside_allowed_paths" if "outside_files" in res else "done",
                        session_id=res["session_id"],
                        report=res["codex_report"],
                        **({"errors": res["errors"]} if res["errors"] else {}),
                        **({"stderr_tail": res["stderr_tail"]} if res["stderr_tail"] else {}),
                    )
                item.update({k: v for k, v in res.items() if k.startswith(("outside_files", "scope_error"))})
                item["report_log"] = save_log(cwd, f"parallel-{wt.slug(t.name)}-report", item.get("report", ""))
                # Chỉ trả mục câu hỏi/lỗi; Claude xem kỹ bằng codex_review_branch, bản đầy đủ ở report_log.
                item["brief"] = brief(item.pop("report", ""))
                if commit:
                    sha = await wt.commit_all(work, f"chore(codex): {t.name}")
                    item["commit"] = sha
                    item["files"] = await branch_files(repo, base, branch) if sha else []
                else:
                    item["files"] = await changed_paths(path)
            except Exception as e:  # một việc lỗi không làm hỏng các việc khác
                item.update(status="error", error=f"{type(e).__name__}: {e}")
            item["elapsed_sec"] = round(time.monotonic() - started)
            ok = item["status"] in ("done", "passed")
            await viz.run_event(cwd, run_id, key, t.name, "ok" if ok else "fail",
                                item.get("error") or item.get("brief", ""), branch=branch, status=item["status"],
                                **({"usage": item["usage"]} if item.get("usage") else {}))
        return item

    try:  # từng việc đã tự bắt lỗi; còn lại là bị huỷ giữa chừng: vẫn đóng lần chạy trên trang
        results = await asyncio.gather(*(one(*m) for m in made))
    except BaseException as e:
        await viz.run_abort(cwd, run_id, e)
        raise
    failed = sum(r["status"] not in ("done", "passed") for r in results)
    usage = sum_usage(r.get("usage") for r in results)
    await viz.run_end(cwd, run_id, "done" if not failed else f"{failed}/{len(results)} việc chưa đạt",
                      codex_calls=sum(r.get("codex_calls", 0) for r in results),
                      elapsed_sec=round(time.monotonic() - t0), **({"usage": usage} if usage else {}))

    owners: dict[str, list[str]] = {}
    for r in results:
        for f in r.get("files", []):
            owners.setdefault(f, []).append(r["name"])
    overlap = {f: names for f, names in owners.items() if len(names) > 1}
    if overlap:
        warnings.append(f"Nhiều việc cùng sửa một file ({len(overlap)} file): merge các nhánh này có thể bị xung đột.")
    for r in results:  # cắt danh sách sau khi đã tính file trùng
        r.update(cap("files", r["files"]) if "files" in r else {})

    page = cwd / LOG_DIR_NAME / viz.PAGE_FILE
    return {
        "repo": str(repo),
        "base": base,
        **({"plan_view": str(page)} if page.is_file() else {}),
        "max_parallel": max(1, max_parallel),
        "codex_calls": sum(r.get("codex_calls", 0) for r in results),
        **({"agy_calls": n} if (n := sum(r.get("agy_calls", 0) for r in results)) else {}),
        **({"usage": usage} if usage else {}),
        "elapsed_sec": round(time.monotonic() - t0),
        "tasks": results,
        "overlapping_files": dict(list(overlap.items())[:FILES_MAX]),
        "warnings": warnings,
        "next": "Review từng nhánh bằng codex_review_branch, merge nhánh đạt, rồi codex_worktree_cleanup.",
    }
