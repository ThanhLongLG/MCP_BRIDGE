"""Kiểm tra thư mục làm việc và ghi log plan/báo cáo vào <working_dir>/.codex-bridge/."""

from __future__ import annotations

import zipfile
from datetime import datetime
from pathlib import Path

from . import config
from .config import ALLOWED_ROOTS, LOG_DIR_NAME
from .redact import redact

ARCHIVE_GLOB = "archive-*.zip"
LOG_BATCH = 10  # nén theo đợt, không nén lại mỗi lần ghi log


def check_dir(working_dir: str) -> Path:
    path = Path(working_dir).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"Thư mục không tồn tại: {path}")
    if ALLOWED_ROOTS and not any(path == r or r in path.parents for r in ALLOWED_ROOTS):
        raise ValueError(f"{path} nằm ngoài CODEX_ALLOWED_ROOTS: {[str(r) for r in ALLOWED_ROOTS]}")
    return path


def clip(text: str, limit: int) -> str:
    """Rút gọn văn bản trả về cho Claude: giữ đầu và cuối, bỏ khúc giữa.

    Giữ phần cuối vì báo cáo của Codex để mục quan trọng nhất ở cuối
    ("Problems / questions for the planner", dòng VERDICT của reviewer).
    """
    if len(text) <= limit:
        return text
    head = limit * 2 // 5
    tail = limit - head
    cut = len(text) - head - tail
    return f"{text[:head]}\n\n[... bỏ {cut} ký tự ở giữa, bản đầy đủ trong report_log ...]\n\n{text[-tail:]}"


# Mục quan trọng nhất trong báo cáo của từng vai (implementer, tester, reviewer).
_BRIEF_HEADERS = ("## Problems", "## Concerns", "## Issues")
BRIEF_CHARS = 400


def brief(report: str) -> str:
    """Chỉ lấy mục câu hỏi / lo ngại / lỗi của báo cáo, để trả về thay cho cả báo cáo.

    Không có mục đó thì rút gọn cả báo cáo. Bản đầy đủ vẫn nằm trong report_log.
    """
    lines = report.strip().splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith(_BRIEF_HEADERS):
            body = []
            for rest in lines[i + 1 :]:
                if rest.startswith("## "):
                    break
                body.append(rest)
            return clip("\n".join(body).strip() or "none", BRIEF_CHARS)
    return clip(report.strip(), BRIEF_CHARS)


def _log_dir(cwd: Path) -> Path:
    """<cwd>/.codex-bridge, từ chối nếu là symlink: Codex ghi được vào dự án, symlink trỏ ra ngoài
    sẽ khiến server ghi/nén/xoá file ở nơi khác hoặc đọc file bí mật vào ngữ cảnh của Claude."""
    log_dir = cwd / LOG_DIR_NAME
    # is_symlink() không nhận ra junction của Windows; resolve() thì có đi theo junction.
    if log_dir.is_symlink() or (log_dir.exists() and log_dir.resolve() != cwd.resolve() / LOG_DIR_NAME):
        raise ValueError(f"{log_dir} là symlink hoặc trỏ ra ngoài dự án: xoá nó rồi chạy lại.")
    return log_dir


def _real_files(log_dir: Path) -> list[Path]:
    """File log thật trong thư mục log (bỏ symlink)."""
    return [f for f in log_dir.iterdir() if f.is_file() and not f.is_symlink()]


def save_log(cwd: Path, kind: str, content: str, ext: str = "md") -> str:
    """Ghi một file log mới, đã che khoá bí mật; trả đường dẫn."""
    content = redact(content)
    log_dir = _log_dir(cwd)
    log_dir.mkdir(exist_ok=True)
    gitignore = log_dir / ".gitignore"
    if not gitignore.exists() and not gitignore.is_symlink():
        gitignore.write_text("*\n", encoding="utf-8")
    stem = f"{datetime.now():%Y%m%d-%H%M%S}-{kind}"
    path = log_dir / f"{stem}.{ext}"
    i = 1
    while True:
        try:
            # "x": chỉ tạo file mới, không bao giờ ghi đè log khác cùng giây (chạy song song)
            with path.open("x", encoding="utf-8") as f:
                f.write(content)
            break
        except FileExistsError:
            path = log_dir / f"{stem}-{i}.{ext}"
            i += 1
    try:
        rotate_logs(log_dir)
    except OSError:
        pass  # dọn log không bao giờ được làm hỏng tool
    return str(path)


def rotate_logs(log_dir: Path, keep: int | None = None, max_mb: float | None = None) -> dict:
    """Nén log cũ thay vì xoá: giữ `keep` file mới nhất, file cũ hơn vào archive-YYYYMM.zip theo tháng.

    Chỉ khi tổng dung lượng các file nén vượt `max_mb` mới xoá file nén cũ nhất, và luôn giữ
    file nén mới nhất. Tên log bắt đầu bằng YYYYMMDD-HHMMSS nên sắp theo tên = theo thời gian.
    """
    keep = config.LOG_KEEP if keep is None else keep
    max_mb = config.LOG_MAX_MB if max_mb is None else max_mb
    loose = sorted(f for f in _real_files(log_dir) if f.name[:8].isdigit())
    archived = 0
    if len(loose) > keep + LOG_BATCH:
        by_month: dict[str, list[Path]] = {}
        for f in loose[: len(loose) - keep]:
            by_month.setdefault(f.name[:6], []).append(f)
        for month, files in by_month.items():
            archive = log_dir / f"archive-{month}.zip"
            if archive.is_symlink():
                continue  # không ghi xuyên qua symlink ra ngoài dự án
            with zipfile.ZipFile(archive, "a", zipfile.ZIP_DEFLATED) as zf:
                names = set(zf.namelist())
                for f in files:
                    arc = f.name
                    i = 1
                    while arc in names:  # hai log cùng tên (cùng giây): giữ cả hai
                        arc = f"{f.stem}-{i}{f.suffix}"
                        i += 1
                    zf.write(f, arc)
                    names.add(arc)
            for f in files:
                f.unlink()
                archived += 1
    archives = sorted(f for f in _real_files(log_dir) if f.match(ARCHIVE_GLOB))
    deleted = []
    while len(archives) > 1 and sum(a.stat().st_size for a in archives) > max_mb * 1024 * 1024:
        oldest = archives.pop(0)
        oldest.unlink()
        deleted.append(oldest.name)
    return {"archived": archived, "deleted_archives": deleted}


def list_logs(cwd: Path, limit: int) -> list[dict]:
    log_dir = _log_dir(cwd)
    if not log_dir.exists():
        return []
    real = _real_files(log_dir)
    files = sorted((f for f in real if f.suffix == ".md"), reverse=True)[:limit]
    # Che lại lúc đọc: log ghi bởi bản cũ chưa được che.
    out = [{"file": f.name, "preview": redact(f.read_text(encoding="utf-8", errors="replace")[:1000])[:500]} for f in files]
    archives = sorted(a.name for a in real if a.match(ARCHIVE_GLOB))
    if archives:
        out.append({"file": "(log cũ hơn đã nén)", "preview": ", ".join(archives)})
    return out
