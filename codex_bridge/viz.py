"""Ghi file Codex vừa sửa (kèm mục đích và diff) vào <dự án>/.codex-bridge/plan.js cho trang plan-view.

Dùng: `before = await snapshot(cwd)` trước khi Codex chạy, `await record(...)` sau đó.
Chỉ ghi file có nội dung đổi trong lần chạy (so hash), để không nhận nhầm chỗ Claude sửa trước đó.
Mục đích từng file lấy từ mục "## Files changed" của báo cáo (Codex tự khai: trang ghi "Codex ghi:").
Dữ liệu chỉ nằm trong file trên máy, không trả về cho Claude (tool chỉ thêm đường dẫn `plan_view`).
Mọi lỗi đều bị nuốt: hiển thị không bao giờ được làm hỏng tool.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from .git import changed_paths, file_diffs, file_hashes, head_time, is_git_repo, tracked_files
from .process import on_progress
from .redact import redact
from .workspace import _log_dir, clip

PLAN_FILE = "plan.js"
PAGE_FILE = "plan-view.html"
PREFIX = "window.PLAN = "
DIFF_MAX = 8000  # ký tự diff mỗi file, để plan.js không phình to
SIZE_MAX = 1_000_000  # ký tự cả plan.js; quá thì bỏ nội dung diff của lần sửa cũ nhất
WHY_MAX = 300
ACTIVITY_MAX = 30
FILES_SHOWN = 200  # số file tối đa ghi vào trang cho mỗi lượt; nhiều hơn thì chỉ ghi còn bao nhiêu
TEMPLATE = Path(__file__).resolve().parent.parent / "docs" / PAGE_FILE

# Server có thể ghi cùng lúc (codex_run_parallel): khoá để không mất bản ghi.
_lock = asyncio.Lock()

# "- path: tóm tắt". Dấu ":" phải có khoảng trắng theo sau, để "D:/x.py" không bị cắt ở ổ đĩa.
_ITEM = re.compile(r"^\s*[-*]\s*`?([^`]+?)`?\s*(?::\s|—|–| - )\s*(.+)$")


async def snapshot(cwd: Path) -> dict[str, str] | None:
    """Hash các file đang khác HEAD trước khi Codex chạy; None nếu không phải git repo hoặc lỗi."""
    try:
        if not await is_git_repo(cwd):
            return None
        return file_hashes(cwd, await changed_paths(cwd))
    except Exception:  # noqa: BLE001 - hiển thị không được làm hỏng tool
        return None


def files_changed(report: str) -> dict[str, str]:
    """Mục "## Files changed" của báo cáo: {đường dẫn: tóm tắt một dòng}."""
    out: dict[str, str] = {}
    inside = False
    for line in report.splitlines():
        if line.startswith("## "):
            inside = line.strip().lower().startswith("## files changed")
            continue
        m = _ITEM.match(line) if inside else None
        if m:
            path = m.group(1).strip().replace("\\", "/").removeprefix("./")
            out[path] = m.group(2).strip()[:WHY_MAX]
    return out


def _why(path: str, purposes: dict[str, str]) -> str:
    if path in purposes:
        return purposes[path]
    # Codex có thể ghi đường dẫn tuyệt đối hoặc chỉ tên file.
    for reported, why in purposes.items():
        if reported.endswith("/" + path) or path.endswith("/" + reported):
            return why
    return ""


def _load(path: Path) -> dict:
    if not path.is_file():
        return {"title": "Việc giao cho Codex", "steps": []}
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("window.PLAN"):
        text = text.split("=", 1)[1].strip()
    data = json.loads(text.rstrip(";").strip())
    return data if isinstance(data, dict) else {"steps": []}


def _edits(plan: dict) -> list[dict]:
    found = list(plan.get("edits", []))
    for s in plan.get("steps", []) if isinstance(plan.get("steps"), list) else []:
        if isinstance(s, dict):
            found += s.get("edits", [])
    return [e for e in found if isinstance(e, dict)]


def _dump(plan: dict) -> str:
    text = PREFIX + json.dumps(plan, ensure_ascii=False, indent=2) + ";\n"
    if len(text) <= SIZE_MAX:
        return text
    # Quá lớn: bỏ nội dung diff từ lần sửa cũ nhất, giữ tên file và số dòng.
    extra = len(text) - SIZE_MAX
    for e in sorted(_edits(plan), key=lambda e: str(e.get("at", ""))):
        if extra <= 0:
            break
        if e.get("diff"):
            extra -= len(json.dumps(e["diff"], ensure_ascii=False))
            e.update(diff="", dropped=True, truncated=False)
    return PREFIX + json.dumps(plan, ensure_ascii=False, indent=2) + ";\n"


def _save(path: Path, plan: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(_dump(plan), encoding="utf-8")
    for wait in (0.05, 0.1, 0.2, None):
        try:
            return os.replace(tmp, path)
        except PermissionError:  # Windows: trình duyệt đang đọc file đúng lúc này
            if wait is None:
                raise
            time.sleep(wait)


def _archive_if_stale(log_dir: Path, plan_path: Path, head_ts: float | None) -> None:
    """Kế hoạch không còn bước "doing" và cũ hơn commit mới nhất = việc trước đã xong:
    chuyển sang `<ngày giờ>-plan.js` (rotate_logs nén cùng log) để trang chỉ hiện việc hiện tại."""
    if head_ts is None or not plan_path.is_file():
        return
    mtime = plan_path.stat().st_mtime
    if mtime >= head_ts:
        return
    steps = _load(plan_path).get("steps") or []
    if any(isinstance(s, dict) and s.get("status") == "doing" for s in steps):
        return
    stem = f"{datetime.fromtimestamp(mtime):%Y%m%d-%H%M%S}-plan"
    dest, i = log_dir / f"{stem}.js", 1
    while dest.exists():
        dest, i = log_dir / f"{stem}-{i}.js", i + 1
    os.replace(plan_path, dest)


TREE_DEPTH = 3  # sâu hơn thì gộp vào thư mục cấp 3
TREE_MAX_DIRS = 400  # quá thì chỉ giữ 2 cấp


def tree_of(paths: list[str]) -> dict:
    """Cây thư mục gọn cho trang: {"dirs": {thư mục: số file trực tiếp}, "total": n}. "" = thư mục gốc.

    Không lưu tên file (dự án lớn sẽ rất nặng); trang tự thêm các file có trong kế hoạch / đã sửa.
    Giữ khớp với scripts/plan_touch.py.
    """
    def count(depth: int) -> dict[str, int]:
        dirs: dict[str, int] = {}
        for p in paths:
            parts = _norm(p).split("/")[:-1][:depth]
            d = "/".join(parts)
            dirs[d] = dirs.get(d, 0) + 1
        return dirs

    dirs = count(TREE_DEPTH)
    if len(dirs) > TREE_MAX_DIRS:
        dirs = count(2)
    return {"dirs": dict(sorted(dirs.items())), "total": len(paths)}


async def _tree(root: Path) -> dict | None:
    try:
        files = await tracked_files(root)
        return tree_of(files) if files else None
    except Exception:  # noqa: BLE001
        return None


def _norm(path: str) -> str:
    return str(path).replace("\\", "/").removeprefix("./")


def _attach(plan: dict, entry: dict, head_ts: float | None = None) -> None:
    """Gắn vào bước "doing" đầu tiên; không có thì vào danh sách ngoài kế hoạch. Cùng file thì giữ bản mới.

    Bước "doing" bị bỏ quên (đã có commit sau lần đầu nó nhận chỗ sửa, `since`) không hứng chỗ sửa mới:
    đưa vào ngoài kế hoạch với `stale_step`. File không có trong `files` của bước thì đánh dấu `off_step`.
    Giữ khớp với scripts/plan_touch.py.
    """
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    step = next((s for s in steps if isinstance(s, dict) and s.get("status") == "doing"), None)
    holder = plan
    if step is not None:
        since = step.setdefault("since", time.time())
        if head_ts is not None and isinstance(since, (int, float)) and since < head_ts:
            entry["stale_step"] = str(step.get("text", ""))[:120]
        else:
            holder = step
            files = {_norm(f) for f in step.get("files", []) if isinstance(f, str)}
            if files and _norm(entry["file"]) not in files:
                entry["off_step"] = True
    edits = [e for e in holder.get("edits", []) if e.get("file") != entry["file"]]
    holder["edits"] = edits + [entry]


def _copy_page(log_dir: Path) -> Path | None:
    page = log_dir / PAGE_FILE
    if not TEMPLATE.is_file() or page.is_symlink():
        return None
    data = TEMPLATE.read_bytes()
    if not page.is_file() or page.read_bytes() != data:
        tmp = log_dir / (PAGE_FILE + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, page)
    return page


async def record(cwd: Path, before: dict[str, str] | None, report: str, label: str,
                 plan_root: Path | None = None) -> str | None:
    """Ghi file đã đổi kể từ `before` vào plan.js của `plan_root` (mặc định `cwd`).

    `cwd` là nơi Codex chạy (có thể là worktree), `plan_root` là dự án người dùng đang xem.
    Trả đường dẫn trang plan-view, hoặc None nếu không ghi được.
    """
    if before is None:
        return None
    try:
        after = file_hashes(cwd, await changed_paths(cwd))
        changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
        diffs = {p: (text, new) for p, text, new in await file_diffs(cwd)}
        hidden, changed = len(changed[FILES_SHOWN:]), changed[:FILES_SHOWN]
        purposes = files_changed(report or "")
        now = _now()
        head_ts = await head_time(plan_root or cwd)
        tree = await _tree(plan_root or cwd)

        def apply(plan: dict) -> None:
            for p in changed:
                diff, new = diffs.get(p, ("", False))  # không có: file vừa trở lại giống HEAD
                body = [ln for ln in diff.splitlines() if not ln.startswith(("+++", "---"))]
                _attach(plan, {
                    "file": p, "by": "codex", "label": label, "at": now, "why": _why(p, purposes),
                    "plus": sum(ln.startswith("+") for ln in body),
                    "minus": sum(ln.startswith("-") for ln in body),
                    "new": new, "truncated": len(diff) > DIFF_MAX, "diff": redact(diff[: 2 * DIFF_MAX])[:DIFF_MAX],
                }, head_ts)
                plan["touched"] = [p] + [f for f in plan.get("touched", []) if f != p]
                plan.setdefault("activity", []).insert(0, {"at": now, "file": p, "tool": f"Codex ({label})"})
            if hidden:
                plan.setdefault("activity", []).insert(0, {"at": now, "file": f"… và {hidden} file khác", "tool": f"Codex ({label})"})
            plan["activity"] = plan.get("activity", [])[:ACTIVITY_MAX]
            if tree:
                plan["tree"] = tree
            if changed:
                plan["updated"] = now

        return await _update(plan_root or cwd, apply)
    except Exception:  # noqa: BLE001 - hiển thị không được làm hỏng tool
        return None


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


async def _update(root: Path, apply, archive: bool = True) -> str | None:
    """Đọc plan.js của `root`, sửa bằng `apply(plan)`, ghi lại nguyên tử; trả đường dẫn trang.

    `archive=False` giữa một lần chạy: không chuyển kế hoạch đi khi đang ghi tiến độ dở.
    """
    log_dir = _log_dir(root)
    head_ts = await head_time(root) if archive else None
    async with _lock:
        log_dir.mkdir(exist_ok=True)
        gitignore = log_dir / ".gitignore"
        if not gitignore.exists() and not gitignore.is_symlink():
            gitignore.write_text("*\n", encoding="utf-8")
        plan_path = log_dir / PLAN_FILE
        if plan_path.is_symlink():
            return None
        _archive_if_stale(log_dir, plan_path, head_ts)
        plan = _load(plan_path)
        apply(plan)
        _save(plan_path, plan)
        page = _copy_page(log_dir)
    return str(page) if page else None


# --- Tiến độ một lần chạy (codex_run_team / codex_run_parallel) -----------------------------
# plan["runs"]: mới nhất trước. Mỗi run có "events" theo thứ tự; event cập nhật tại chỗ theo "key"
# (vd. "r2-reviewer" chuyển từ running sang ok), để trang thấy vai nào đang chạy ngay lúc này.

RUNS_MAX = 10
DETAIL_MAX = 1500  # output test / ý reviewer hiện trên trang
TASK_MAX = 4000  # plan đã giao, hiện trên trang
LIVE_KEEP = 8  # số thao tác gần nhất giữ cho mỗi vai / việc
LIVE_SEC = 2  # ghi thao tác mới nhất ra trang nhiều nhất ngần này giây một lần


def _run(plan: dict, run_id: str) -> dict:
    runs = plan.setdefault("runs", [])
    found = next((r for r in runs if isinstance(r, dict) and r.get("id") == run_id), None)
    if found is None:  # Claude ghi đè plan.js giữa chừng: tạo lại khung để không mất tiến độ
        found = {"id": run_id, "tool": "", "title": "", "started": _now(), "status": "running", "events": []}
        runs.insert(0, found)
    return found


def _clip_tail(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= DETAIL_MAX else "…" + text[-DETAIL_MAX:]


async def run_start(root: Path, tool: str, title: str, task: str = "") -> str | None:
    """Mở một lần chạy; trả id để gửi sự kiện (None = không ghi được, các hàm sau tự bỏ qua).

    `task`: plan đã giao, để người xem trang biết agent đang làm việc gì.
    """
    run_id = f"{datetime.now():%Y%m%d-%H%M%S-%f}"
    title, task = redact(title), redact(task)
    try:
        tree = await _tree(root)
        def apply(plan: dict) -> None:
            runs = [r for r in plan.get("runs", []) if isinstance(r, dict)]
            runs.insert(0, {"id": run_id, "tool": tool, "title": title[:200], "started": _now(),
                            "status": "running", "events": [], "task": clip(task, TASK_MAX)})
            plan["runs"] = runs[:RUNS_MAX]
            if tree:
                plan["tree"] = tree
            plan["updated"] = _now()

        await _update(root, apply)
        return run_id
    except Exception:  # noqa: BLE001
        return None


async def run_event(root: Path, run_id: str | None, key: str, title: str, state: str,
                    detail: str = "", **extra) -> None:
    """Thêm hoặc cập nhật sự kiện `key`. state: running | ok | fail | warn."""
    if not run_id:
        return
    detail, extra = redact(detail), {k: redact(v) for k, v in extra.items()}
    try:
        def apply(plan: dict) -> None:
            events = _run(plan, run_id).setdefault("events", [])
            ev = next((e for e in events if e.get("key") == key), None)
            if ev is None:
                ev = {"key": key}
                events.append(ev)
            ev.update(title=title, state=state, at=_now(), **extra)
            if detail:
                ev["detail"] = _clip_tail(detail)
            plan["updated"] = _now()

        await _update(root, apply, archive=False)
    except Exception:  # noqa: BLE001
        pass


@asynccontextmanager
async def live(root: Path, run_id: str | None, key: str):
    """Trong khối này, thao tác agent báo qua `process.on_progress` được ghi vào sự kiện `key` (`live`).

    Gom lại rồi ghi mỗi LIVE_SEC giây, vì mỗi lần ghi là viết lại cả plan.js.
    """
    seen: list[dict] = []
    fresh = False

    def push(text: str) -> None:
        nonlocal fresh
        seen.append({"at": _now(), "text": text})
        del seen[:-LIVE_KEEP]
        fresh = True

    async def flush() -> None:
        nonlocal fresh
        if not fresh:
            return
        fresh = False
        try:
            def apply(plan: dict) -> None:
                ev = next((e for e in _run(plan, run_id).get("events", []) if e.get("key") == key), None)
                if ev is not None:
                    ev["live"] = list(seen)
                    plan["updated"] = _now()

            await _update(root, apply, archive=False)
        except Exception:  # noqa: BLE001 - trang không cập nhật được lần này thì lần sau ghi lại
            fresh = True

    async def loop() -> None:
        while True:
            await asyncio.sleep(LIVE_SEC)
            await flush()

    if not run_id:
        yield
        return
    token = on_progress.set(push)
    task = asyncio.ensure_future(loop())
    try:
        yield
    finally:
        on_progress.reset(token)
        task.cancel()
        await flush()


def page_path(root: Path) -> str | None:
    """Đường dẫn trang plan-view của dự án nếu đã có."""
    try:
        page = _log_dir(root) / PAGE_FILE
        return str(page) if page.is_file() else None
    except Exception:  # noqa: BLE001
        return None


async def run_abort(root: Path, run_id: str | None, exc: BaseException) -> None:
    """Tool lỗi văng ra giữa chừng: đóng lần chạy ("error") để trang không kẹt ở "đang chạy".

    shield: kể cả khi tool bị huỷ (CancelledError) vẫn cố ghi xong; mọi lỗi ở đây bị nuốt.
    """
    try:
        await asyncio.shield(run_end(root, run_id, "error", error=f"{type(exc).__name__}: {exc}"[:300]))
    except BaseException:  # noqa: BLE001 - lỗi gốc mới là thứ cần ném tiếp
        pass


async def run_codex(cwd: Path, tool: str, title: str, label: str, writes: bool, exec_fn, task: str = "") -> dict:
    """Một lượt Codex có tiến độ trên trang (codex_run_plan, codex_followup).

    Mở lần chạy ngay từ đầu (trang có sẵn, hiện "đang chạy"), gọi `exec_fn()`, ghi file đã đổi,
    đóng lần chạy. Kết quả thêm `plan_view` nếu có trang.
    """
    before = await snapshot(cwd) if writes else None
    run_id = await run_start(cwd, tool, title, task)
    await run_event(cwd, run_id, "codex", "Codex", "running")
    try:
        async with live(cwd, run_id, "codex"):
            res = await exec_fn()
    except BaseException as e:
        await run_abort(cwd, run_id, e)
        raise
    ok = res.get("exit_code") == 0
    await run_event(cwd, run_id, "codex", "Codex", "ok" if ok else "fail", clip(res.get("codex_report", ""), DETAIL_MAX))
    page = await record(cwd, before, res.get("codex_report", ""), label)
    # codex_followup nối phiên cũ: số token là của cả phiên, không phải của lần chạy này, nên không hiện.
    usage = res.get("session_usage") if tool != "codex_followup" else None
    await run_end(cwd, run_id, "done" if ok else "failed", codex_calls=1, **({"usage": usage} if usage else {}))
    if page := page or page_path(cwd):
        res["plan_view"] = page
    return res


def title_of(text: str) -> str:
    """Dòng đầu có chữ của plan, bỏ tiền tố "Goal:", để làm tên lần chạy."""
    line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    line = re.sub(r"^(#+\s*)?(goal|mục tiêu)\s*:?\s*", "", line, flags=re.I)
    return line[:120] or "Codex"


async def run_end(root: Path, run_id: str | None, status: str, **extra) -> None:
    if not run_id:
        return
    extra = {k: redact(v) for k, v in extra.items()}
    try:
        def apply(plan: dict) -> None:
            run = _run(plan, run_id)
            run.update(status=status, ended=_now(), **extra)
            for e in run.get("events", []):  # vai bị dừng giữa chừng không còn "đang chạy"
                if e.get("state") == "running":
                    e["state"] = "warn"
            plan["updated"] = _now()

        await _update(root, apply, archive=False)
    except Exception:  # noqa: BLE001
        pass
