"""Ảnh gửi kèm cho agent (`images`, `preview_images`): kiểm tra đường dẫn, và lời dặn khi cho agent xem kết quả.

Codex nhận ảnh qua cờ `--image=`. agy không có cờ này nên tự mở file theo đường dẫn ghi trong prompt.
"""

from __future__ import annotations

from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
IMAGES_MAX = 4
IMAGE_MAX_MB = 20
# Dấu phẩy: Codex CLI tách một giá trị --image thành nhiều file. Còn lại: codex.cmd trên Windows chạy qua cmd.exe.
_BAD_CHARS = set(',&|<>^%"\r\n')

LOOK_PROMPT = """The checks passed. These images were rendered from your work: {names}.
Look at them closely, like an art director seeing the result for the first time, and compare them with the goal and plan.
Look for: broken, detached or missing shapes, stray boxes, clipping, things covering faces or text, unreadable text,
wrong poses, weak or empty composition, and key moments that do not read clearly.
Fix the most visible problems (at most 6). Keep what already looks good and do not restructure the project.
If nothing is worth changing, change nothing and say so. Then reply with the same 4-section report,
naming in "## Done" each problem you saw and how you fixed it.
"""


def normalize(cwd: Path, images: list[str] | None) -> list[str]:
    """Đường dẫn tương đối theo `cwd` (dùng `/`). Ảnh phải nằm trong `cwd`; chưa cần có sẵn trên đĩa."""
    if not images:
        return []
    if len(images) > IMAGES_MAX:
        raise ValueError(f"Tối đa {IMAGES_MAX} ảnh mỗi lần: hãy ghép nhiều khung hình thành một ảnh.")
    root, out = cwd.resolve(), []
    for raw in images:
        path = (root / raw).resolve()  # đi theo symlink/junction: link trỏ ra ngoài cũng bị từ chối
        if root not in path.parents:
            raise ValueError(f"Ảnh phải nằm trong working_dir: {raw!r}")
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() not in IMAGE_EXTS:
            raise ValueError(f"Không phải ảnh được hỗ trợ ({', '.join(sorted(IMAGE_EXTS))}): {raw!r}")
        if bad := _BAD_CHARS.intersection(rel):
            raise ValueError(f"Tên ảnh có ký tự không dùng được {sorted(bad)}: {raw!r}")
        out.append(rel)
    return out


def problem(cwd: Path, images: list[str], newer_than: float | None = None) -> str | None:
    """Lý do chưa gửi được ảnh (thiếu, quá lớn, trỏ ra ngoài dự án, cũ hơn `newer_than`); None nếu dùng được."""
    try:
        normalize(cwd, images)  # agent có thể vừa thay ảnh bằng link trỏ ra ngoài
    except ValueError as e:
        return str(e)
    for rel in images:
        path = cwd / rel
        if not path.is_file():
            return f"Không thấy ảnh {rel}"
        stat = path.stat()
        if stat.st_size > IMAGE_MAX_MB * 1024 * 1024:
            return f"Ảnh {rel} lớn hơn {IMAGE_MAX_MB} MB"
        if newer_than is not None and stat.st_mtime < newer_than:
            return f"Ảnh {rel} là ảnh cũ: lệnh kiểm tra không tạo lại nó"
    return None


def check(cwd: Path, images: list[str] | None) -> list[str]:
    """Như `normalize`, thêm yêu cầu ảnh đang có trên đĩa."""
    rels = normalize(cwd, images)
    if reason := problem(cwd, rels):
        raise ValueError(reason)
    return rels
