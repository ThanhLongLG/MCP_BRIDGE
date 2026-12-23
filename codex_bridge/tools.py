"""Các tool MCP mà Claude gọi. Chỉ ghép các phần lại, không chứa logic riêng."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from .codex import check_session_id, codex_exec, model_args
from . import worktree as wt
from .config import (
    DEFAULT_TIMEOUT,
    DIFF_CHARS,
    MAX_PARALLEL,
    MAX_PARALLEL_TASKS,
    PLAN_HEADER,
    REPORT_CHARS,
    TEAM_MAX_CODEX_CALLS,
    TEAM_MAX_ROUNDS,
    TEAM_MAX_VISUAL_ROUNDS,
)
from .git import GIT, branch_diff, git_diff, git_summary
from .parallel import ParallelTask, run_parallel
from .roles import RoleName, RoleSetting
from .team import run_team
from . import checkpoint, images as img, scope, viz
from .workspace import check_dir, clip, list_logs, save_log

# Kẹp tham số số học do Claude truyền vào: giá trị âm, 0 hay quá lớn không làm hỏng server.
MAX_TIMEOUT = max(DEFAULT_TIMEOUT, 4 * 3600)


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(int(value), hi))


def _timeout(value: int) -> int:
    return _clamp(value, 10, MAX_TIMEOUT)


def _chars(value: int) -> int:
    return _clamp(value, 1000, 10 * DIFF_CHARS)


def _images(cwd: Path, images: list[str] | None) -> dict:
    """Tham số thêm cho codex_exec; rỗng khi không có ảnh, để lệnh gọi giống hệt lúc chưa có tính năng này."""
    rels = img.check(cwd, images)
    return {"images": rels} if rels else {}


async def codex_run_plan(
    plan: str,
    working_dir: str,
    sandbox: Literal["read-only", "workspace-write"] = "workspace-write",
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
    reasoning_effort: str | None = None,
    allowed_paths: list[str] | None = None,
    images: list[str] | None = None,
) -> dict:
    """Giao một kế hoạch cho Codex CLI thực hiện trong `working_dir` và chờ kết quả.

    Viết `plan` như giao việc cho một lập trình viên giỏi nhưng chưa biết dự án:
    mục tiêu, bối cảnh (file liên quan, quy ước code), các bước đánh số với đường dẫn file cụ thể,
    tiêu chí hoàn thành và lệnh kiểm tra (test/build). Một plan = một việc nhỏ, rõ ràng.

    Trả về báo cáo của Codex (dài quá thì bỏ khúc giữa; bản đầy đủ ở `report_log`), `session_id`
    (dùng cho codex_followup), và danh sách file thay đổi.
    `session_usage`: số token của phiên (nếu Codex có báo).
    Sau đó nên gọi `codex_review_changes` để tự kiểm tra diff trước khi báo người dùng.
    sandbox="read-only" dùng khi chỉ muốn Codex phân tích, không sửa file.
    Model và mức suy luận: bỏ trống = dùng mặc định của Codex (model mới nhất, effort trong cấu hình
    Codex, thường là medium). Chỉ đặt khi người dùng yêu cầu.
    `reasoning_effort`: ví dụ low | medium | high.
    `allowed_paths`: file/thư mục (theo working_dir) Codex được sửa, ví dụ ["src/pay", "README.md"]. Sửa ra
    ngoài thì kết quả có `outside_files` (không tự hoàn tác): xem lại, rồi giữ hoặc nhờ Codex trả về như cũ.
    `images`: ảnh trong working_dir cho Codex nhìn (mẫu thiết kế, ảnh chụp kết quả), tối đa 4.
    """
    cwd = check_dir(working_dir)
    model_args(model, reasoning_effort)
    extra = _images(cwd, images)
    allowed = await scope.prepare(cwd, allowed_paths)
    plan_path = save_log(cwd, "plan", plan)
    result = await viz.run_codex(
        cwd, "codex_run_plan", viz.title_of(plan), "run_plan", sandbox == "workspace-write",
        lambda: scope.guard(cwd, allowed, lambda: codex_exec(
            PLAN_HEADER + plan + scope.rule(allowed), cwd, sandbox, model, _timeout(timeout_sec),
            effort=reasoning_effort, **extra,
        )),
        task=plan,
    )
    result["report_log"] = save_log(cwd, "report", result["codex_report"])
    result["codex_report"] = clip(result["codex_report"], REPORT_CHARS)
    result["plan_log"] = plan_path
    result.update(await git_summary(cwd))
    return result


async def codex_followup(
    session_id: str,
    message: str,
    working_dir: str,
    sandbox: Literal["read-only", "workspace-write"] = "workspace-write",
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
    reasoning_effort: str | None = None,
    allowed_paths: list[str] | None = None,
    images: list[str] | None = None,
) -> dict:
    """Gửi phản hồi/chỉnh sửa tiếp cho Codex trong CÙNG phiên (Codex nhớ ngữ cảnh trước đó).

    Dùng sau khi review diff: nêu cụ thể chỗ sai (file, dòng, lý do) và việc cần sửa,
    hoặc trả lời câu hỏi trong mục "Problems / questions for the planner" của báo cáo.
    Nếu codex_run_plan đã chọn `model` / `reasoning_effort`, truyền lại giống vậy để Codex không đổi
    giữa chừng (có thể tăng effort khi Codex làm sai nhiều lần). `allowed_paths` cũng vậy: không tự nhớ
    từ lần trước, truyền lại nếu vẫn cần giới hạn.
    `images`: ảnh trong working_dir gửi kèm, ví dụ ảnh chụp chỗ hiển thị sai (tối đa 4).
    `session_usage` là số token CỘNG DỒN của cả phiên, không phải của riêng lượt này.
    """
    cwd = check_dir(working_dir)
    check_session_id(session_id)
    model_args(model, reasoning_effort)
    extra = _images(cwd, images)
    allowed = await scope.prepare(cwd, allowed_paths)
    save_log(cwd, "followup", message)
    result = await viz.run_codex(
        cwd, "codex_followup", viz.title_of(message), "followup", sandbox == "workspace-write",
        lambda: scope.guard(cwd, allowed, lambda: codex_exec(
            message + scope.rule(allowed), cwd, sandbox, model, _timeout(timeout_sec),
            resume_session=session_id, effort=reasoning_effort, **extra,
        )),
        task=message,
    )
    result["report_log"] = save_log(cwd, "report", result["codex_report"])
    result["codex_report"] = clip(result["codex_report"], REPORT_CHARS)
    result.update(await git_summary(cwd))
    return result


async def codex_review_changes(
    working_dir: str, paths: list[str] | None = None, max_chars: int = DIFF_CHARS
) -> dict:
    """Lấy git diff hiện tại so với HEAD (và danh sách file mới chưa track) để review việc Codex đã làm.

    Diff ngắn hơn `max_chars` thì trả nguyên. Dài hơn thì `diff` = null và chỉ có `diff_stat`
    (file nào đổi bao nhiêu dòng): khi đó gọi lại với `paths` = vài file quan trọng nhất mỗi lần,
    thay vì tăng `max_chars`, để đỡ tốn ngữ cảnh. Nội dung file mới chưa track không nằm trong diff:
    đọc trực tiếp nếu cần. Chỉ xem thay đổi bên trong `working_dir`; mọi đường dẫn tính theo thư mục đó.
    """
    return await git_diff(check_dir(working_dir), _chars(max_chars), paths=paths, overflow="stat")


async def codex_history(working_dir: str, limit: int = 10) -> list[dict]:
    """Liệt kê các plan/báo cáo gần đây trong <working_dir>/.codex-bridge/ (mới nhất trước)."""
    return list_logs(check_dir(working_dir), _clamp(limit, 1, 100))


async def codex_run_team(
    goal: str,
    plan: str,
    working_dir: str,
    verify_cmd: str,
    quick_verify_cmd: str | None = None,
    write_tests: bool = True,
    review: bool = True,
    max_rounds: int = TEAM_MAX_ROUNDS,
    max_codex_calls: int = TEAM_MAX_CODEX_CALLS,
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
    reasoning_effort: str | None = None,
    role_settings: dict[RoleName, RoleSetting] | None = None,
    allowed_paths: list[str] | None = None,
    preview_images: list[str] | None = None,
    visual_rounds: int = 1,
) -> dict:
    """Giao một mục tiêu cho NHÓM Codex chia vai và tự lặp tới khi đạt, có giới hạn.

    Luồng: implementer làm theo plan -> tester viết test (nếu write_tests) -> server chạy
    `verify_cmd` -> reviewer đọc diff (nếu review, chỉ đọc; CHỈ khi kiểm tra đã đạt) -> chưa đạt thì
    implementer sửa trong cùng phiên, lặp tối đa `max_rounds` vòng và `max_codex_calls` lượt agent
    (tính cả Codex lẫn agy).

    `verify_cmd` là MỘT lệnh bất kỳ, exit code 0 = đạt, ví dụ "pytest -q", "npm test",
    "python scripts/check_video.py". Không qua shell (không &&, |); chương trình phải nằm trong
    CODEX_VERIFY_ALLOW. Server tự chạy lệnh này nên không tốn lượt Codex.
    `quick_verify_cmd` (tuỳ chọn): lệnh nhanh dùng mỗi vòng, ví dụ chỉ chạy test liên quan;
    khi đạt, `verify_cmd` đầy đủ được chạy một lần ở cuối.

    `status` cho biết vì sao dừng: passed | max_rounds_reached | stuck_no_changes |
    stuck_same_failure | tester_touched_source | verify_timeout | final_verify_failed |
    codex_budget_exhausted | time_budget_exhausted | <role>_failed | no_session_id |
    error (lỗi giữa chừng, xem `error`; các bước đã chạy vẫn còn trong `steps`) | outside_allowed_paths.
    `allowed_paths`: file/thư mục (theo working_dir) được sửa, ví dụ ["src/pay"]; tester vẫn được thêm file test
    ở chỗ khác. Vai nào sửa ra ngoài thì dừng ngay, xem `outside_files` (không tự hoàn tác).
    Mốc để quay lại: `checkpoint_start` (trước khi Codex chạy) và `checkpoint` trong từng vòng của `rounds` (code
    được kiểm tra ở vòng đó). So hai mốc bằng `git diff <mốc> <mốc>`; vòng sau làm hỏng thì dùng codex_restore_checkpoint.
    Luôn tự xem lại `rounds` và diff trước khi báo người dùng; dù status là passed cũng vậy.
    `review.diff_omitted` trong `rounds`: file reviewer không được đưa đủ diff (quá dài), hãy tự xem kỹ.
    `review.minor_issues`: số lỗi nhỏ reviewer ghi nhận nhưng không chặn duyệt; đọc chúng trong báo cáo rồi tự quyết.
    `usage`: số token Codex đã dùng (tổng, và riêng từng bước trong `steps`).
    Trong `steps`, chỉ bước cuối và lần review cuối có `report`; các bước khác chỉ có `brief`
    (mục câu hỏi/lỗi của báo cáo), bản đầy đủ ở `report_log`.
    Model và mức suy luận: bỏ trống = dùng mặc định của Codex (model mới nhất, effort trong cấu hình
    Codex, thường là medium). Chỉ đặt khi người dùng yêu cầu.
    `role_settings` chọn riêng cho từng vai, ví dụ
    {"reviewer": {"reasoning_effort": "low"}, "implementer": {"reasoning_effort": "high"}};
    vai không ghi thì dùng `model` / `reasoning_effort` chung.
    `engine: "agy"` (Gemini) cho reviewer hoặc implementer: KHÔNG BAO GIỜ tự chọn, chỉ đặt khi người dùng
    yêu cầu rõ (ví dụ "cho Gemini làm giao diện"). Implementer bằng agy chỉ sửa file trong dự án: không chạy
    được lệnh, không xoá được file; agy lỗi thì vai đó chuyển sang Codex. Xem `engine` trong `steps`.
    `preview_images`: CHỈ cho việc cần nhìn (giao diện, hình vẽ, video), không dùng cho code thường. Là ảnh trong
    working_dir mà lệnh kiểm tra mỗi vòng tạo ra; khi đã đạt, implementer xem ảnh rồi sửa hình, tối đa `visual_rounds`
    lần (mỗi lần thêm một lượt agent). Kết quả ở `look` trong `rounds`; hãy tự xem ảnh cuối trước khi báo người dùng.
    """
    cwd = check_dir(working_dir)
    return await run_team(
        goal,
        plan,
        cwd,
        verify_cmd,
        quick_verify_cmd=quick_verify_cmd,
        write_tests=write_tests,
        review=review,
        max_rounds=max(1, max_rounds),
        max_codex_calls=max(1, max_codex_calls),
        model=model,
        timeout_sec=_timeout(timeout_sec),
        reasoning_effort=reasoning_effort,
        role_settings=role_settings,
        allowed_paths=allowed_paths,
        preview_images=preview_images,
        visual_rounds=_clamp(visual_rounds, 1, TEAM_MAX_VISUAL_ROUNDS),
    )


async def codex_restore_checkpoint(working_dir: str, checkpoint_ref: str, apply: bool = False) -> dict:
    """Đưa các file trong working_dir về đúng một mốc của codex_run_team (`checkpoint_start` hoặc `rounds[i].checkpoint`).

    Mặc định chỉ XEM TRƯỚC: `would_restore`, `would_delete`, không đổi gì. Cho người dùng xem hai danh sách đó và HỎI,
    được đồng ý mới gọi lại với apply=True: mọi thay đổi sau mốc, kể cả chỗ người dùng tự sửa, bị thay bằng bản cũ, và
    file tạo sau mốc bị xoá. Hiện trạng được chụp trước vào `undo`: gọi tool này với `undo` để huỷ việc quay lại.
    Không đụng tới commit, nhánh, phần đã `git add` và file bị gitignore. Dùng đúng `working_dir` của lần chạy đó.
    Sau khi quay lại, phiên Codex cũ vẫn nhớ code mới hơn: nói rõ trong codex_followup, hoặc giao plan mới.
    """
    return await checkpoint.restore(check_dir(working_dir), checkpoint_ref, apply)


async def codex_run_parallel(
    tasks: list[ParallelTask],
    working_dir: str,
    max_parallel: int = MAX_PARALLEL,
    commit: bool = True,
    model: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT,
    reasoning_effort: str | None = None,
    role_settings: dict[RoleName, RoleSetting] | None = None,
) -> dict:
    """Chạy nhiều việc ĐỘC LẬP cùng lúc, mỗi việc trong một git worktree + nhánh `codex/<tên>` riêng.

    Chỉ dùng khi các việc không sửa chung file (ví dụ module khác nhau; nên đặt `allowed_paths` cho từng việc); việc phụ thuộc nhau thì
    chạy tuần tự bằng codex_run_plan/codex_run_team. Worktree tạo từ HEAD (commit cuối) của repo,
    đặt cạnh repo ở `<repo>.codex-wt/<tên>`. `working_dir` là thư mục con thì Codex và `verify_cmd` chạy
    trong đúng thư mục con đó của worktree, và chỉ thay đổi trong đó được commit.
    Mỗi việc có `verify_cmd` thì chạy bằng nhóm vai như codex_run_team, không có thì một implementer
    (Codex, hoặc agy nếu role_settings chọn). Tối đa `max_parallel` Codex cùng lúc; tất cả dùng chung
    hạn mức của tài khoản. Với commit=True, kết quả mỗi việc được commit lên nhánh riêng của nó.

    Mỗi việc trả `brief` (mục câu hỏi/lỗi trong báo cáo của Codex), bản đầy đủ ở `report_log`, và `usage` (số token Codex).
    Server KHÔNG merge. Sau đó: xem `overlapping_files` (nguy cơ xung đột), review từng nhánh bằng
    codex_review_branch, hỏi người dùng trước khi merge, rồi gọi codex_worktree_cleanup.
    `model`, `reasoning_effort`, `role_settings`: như codex_run_team.
    """
    cwd = check_dir(working_dir)
    return await run_parallel(
        cwd,
        tasks,
        max_parallel=_clamp(max_parallel, 1, MAX_PARALLEL_TASKS),
        commit=commit,
        model=model,
        timeout_sec=_timeout(timeout_sec),
        reasoning_effort=reasoning_effort,
        role_settings=role_settings,
    )


async def codex_review_branch(
    working_dir: str, branch: str, paths: list[str] | None = None, max_chars: int = DIFF_CHARS
) -> dict:
    """Lấy diff của một nhánh (ví dụ codex/xuat-csv) so với điểm nó tách khỏi HEAD, giống xem một PR.

    Như codex_review_changes: diff dài hơn `max_chars` thì chỉ trả `diff_stat`; xem tiếp bằng `paths`.
    """
    cwd = check_dir(working_dir)
    return await branch_diff(await wt.repo_root(cwd), branch, _chars(max_chars), paths=paths, overflow="stat")


async def codex_worktree_cleanup(working_dir: str, names: list[str] | None = None, force: bool = False) -> dict:
    """Gỡ các worktree do codex_run_parallel tạo (mặc định tất cả, hoặc theo `names`). GIỮ NGUYÊN các nhánh.
    Worktree codex/* nằm ngoài `<repo>.codex-wt` là của người dùng: luôn bỏ qua, kể cả force=True.

    Worktree còn thay đổi chưa commit sẽ bị bỏ qua, trừ khi force=True (mất các thay đổi đó).
    Xoá nhánh sau khi đã merge hoặc bỏ thì người dùng tự làm: `git branch -d codex/<tên>`.
    """
    repo = await wt.repo_root(check_dir(working_dir))
    wanted = {wt.BRANCH_PREFIX + wt.slug(n) for n in names} if names else None
    parent = wt.wt_home(repo)
    removed, skipped = [], []
    for item in await wt.list_codex_worktrees(repo):
        if wanted is not None and item["branch"] not in wanted:
            continue
        if item.pop("ours"):
            ok, err = await wt.remove(repo, item["path"], force=force)
        else:
            ok, err = False, f"Không do codex-bridge tạo (nằm ngoài {parent}): để người dùng tự gỡ."
        (removed if ok else skipped).append({**item, **({} if ok else {"reason": err})})
    await wt.run([*GIT, "worktree", "prune"], repo)
    if parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()  # không còn worktree nào: bỏ luôn thư mục <repo>.codex-wt rỗng
    return {"removed": removed, "skipped": skipped}


ALL_TOOLS = [
    codex_run_plan,
    codex_followup,
    codex_review_changes,
    codex_history,
    codex_run_team,
    codex_restore_checkpoint,
    codex_run_parallel,
    codex_review_branch,
    codex_worktree_cleanup,
]
