"""Các vai Codex dùng trong codex_run_team. Vai là dữ liệu: thêm vai mới = thêm một mục vào ROLES.

Lời dặn (header) viết bằng tiếng Anh vì gửi cho Codex, giống PLAN_HEADER.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from .config import PLAN_HEADER, TEAM_MAX_NEW_TESTS

RoleName = Literal["implementer", "tester", "reviewer"]


Engine = Literal["codex", "agy"]
# reviewer: agy chỉ đọc. implementer: agy sửa file. tester không dùng agy (cần chạy test).
AGY_ROLES = {"reviewer", "implementer"}


class RoleSetting(BaseModel):
    """Cài đặt riêng cho một vai. Bỏ trống = dùng `model` / `reasoning_effort` chung (với Codex)."""

    engine: Engine = Field(
        "codex",
        description='"agy" = Gemini qua Antigravity CLI, cho vai reviewer hoặc implementer. '
        "CHỈ đặt khi người dùng yêu cầu rõ; lỗi thì tự quay về Codex.",
    )
    model: str | None = Field(None, description="Tên model cho vai này (model Codex, hoặc model agy nếu engine=agy).")
    reasoning_effort: str | None = Field(None, description="Mức suy luận cho vai này, ví dụ low | medium | high.")


def pick_engine(role: str, role_settings: dict | None) -> str:
    s = (role_settings or {}).get(role)
    return s.engine if s is not None else "codex"


def pick_settings(
    role: str, role_settings: dict | None, model: str | None, effort: str | None
) -> tuple[str | None, str | None]:
    """Thứ tự ưu tiên: cài đặt riêng của vai > tham số chung > biến môi trường > mặc định của Codex."""
    s = (role_settings or {}).get(role)
    if s is None:
        return model, effort
    if s.engine == "agy":  # model/effort chung là của Codex: agy chỉ dùng cài đặt riêng của vai (hoặc AGY_MODEL)
        return s.model, s.reasoning_effort
    return s.model or model, s.reasoning_effort or effort


@dataclass(frozen=True)
class Role:
    name: str
    sandbox: str  # "read-only" | "workspace-write"
    header: str
    # Codex trả JSON theo `schema` thì dùng `schema_header` thay `header`; agy luôn dùng `header`.
    schema: dict | None = None
    schema_header: str = ""


IMPLEMENTER = Role("implementer", "workspace-write", PLAN_HEADER)

TESTER = Role(
    "tester",
    "workspace-write",
    f"""You are the TESTER. Another agent (the implementer) just changed this codebase to reach the goal below.
Your only job is to add or update automated checks for the behaviour the plan asks for.
Rules:
- Only create or edit test files, placed and named the way this project already does it (for example test_*.py,
  *_test.go, *.test.ts, *_spec.rb, FooTest.java, FooTests.cs, or files under a tests/ or *.Tests/ folder).
  Never edit source files. If the source looks wrong, say so in your report instead of fixing it.
- Take the expected results from the goal and plan, never from what the current code happens to do. If a correct test
  fails because the source is wrong, keep the test and list it under "Concerns": the implementer will fix the source.
- Add at most {TEAM_MAX_NEW_TESTS} new test cases, only for behaviour in the plan. Do not delete or weaken existing tests.
- Keep tests fast: no network, no sleeping, no large fixtures.
- You may run the new tests once to check they are valid. Do not run long suites; the planner runs the verification command.
- Do NOT commit or push.

When finished, reply briefly (one line per bullet, no code):
## Tests added
- <file>: <what each new test checks>
## Concerns about the implementation
- <anything that looks wrong; write "none" if none>
""",
)

_REVIEW_TASK = """You are the REVIEWER. Do not modify any file. Review the current changes against the goal and plan below.
Look for: requirements in the plan that are missing, bugs, edge cases, changes outside the plan's scope,
and tests that were weakened or deleted. Ignore style nitpicks.
Give every issue a severity:
- blocking: a plan requirement that is missing or wrong, a bug someone can really hit, data loss, a security hole,
  a change outside the plan's scope, or a weakened or deleted test. If a real bug could be either, choose blocking.
- minor: anything else worth telling the planner. It does not hold up the work, so never use it for a real bug.

"""

# Chế độ schema chặt của OpenAI: mọi thuộc tính phải nằm trong `required`, và cấm thuộc tính lạ.
REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["issues", "verdict"],
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["severity", "file", "line", "problem", "fix"],
                "properties": {
                    "severity": {"type": "string", "enum": ["blocking", "minor"]},
                    "file": {"type": "string"},
                    "line": {"type": ["integer", "null"]},
                    "problem": {"type": "string"},
                    "fix": {"type": "string"},
                },
            },
        },
        "verdict": {"type": "string", "enum": ["APPROVE", "CHANGES_REQUESTED"]},
    },
}

REVIEWER = Role(
    "reviewer",
    "read-only",
    _REVIEW_TASK
    + """Reply in exactly this format, at most 8 issues, one line each, no code blocks:
## Issues
- [blocking] <file:line> <problem> -> <what to change>
- [minor] <file:line> <problem> -> <what to change>   (write "none" if there are no issues)
VERDICT: APPROVE
or
VERDICT: CHANGES_REQUESTED
Use CHANGES_REQUESTED only when there is at least one [blocking] issue. The VERDICT line must be the last line.
""",
    schema=REVIEW_SCHEMA,
    schema_header=_REVIEW_TASK
    + """Your final answer is JSON with these fields:
- issues: at most 8, most serious first, empty when there are none. `problem` and `fix` are one short sentence each,
  no code blocks. `line` is null when the issue is not about one line.
- verdict: CHANGES_REQUESTED when there is at least one blocking issue, otherwise APPROVE.
""",
)

ROLES = {r.name: r for r in (IMPLEMENTER, TESTER, REVIEWER)}


def render_review(report: str) -> str:
    """JSON theo REVIEW_SCHEMA -> cùng dạng văn bản như reviewer agy (`## Issues` ... `VERDICT:`), để log, trang
    plan-view và lời nhắn cho implementer dùng chung một dạng. Không phải JSON đúng schema thì trả nguyên văn.

    Có liệt kê lỗi thì kết luận theo mức lỗi, không theo `verdict`: chỉ toàn lỗi minor là duyệt (không tốn thêm một
    vòng sửa + review), có lỗi blocking là chưa duyệt.
    """
    try:
        data = json.loads(report)
        verdict, issues = data["verdict"], data["issues"]
        if verdict not in REVIEW_SCHEMA["properties"]["verdict"]["enum"]:
            return report
        lines, levels = [], set()
        for i in issues:
            if i["severity"] not in ("blocking", "minor"):
                return report
            levels.add(i["severity"])
            where = f"{i['file']}:{i['line']}" if i["line"] is not None else i["file"]
            # Gộp thành một dòng: nội dung lỗi không thể tạo ra một dòng VERDICT giả.
            lines.append("- " + " ".join(f"[{i['severity']}] {where} {i['problem']} -> {i['fix']}".split()))
    except (ValueError, TypeError, KeyError):
        return report
    if levels:
        verdict = "CHANGES_REQUESTED" if "blocking" in levels else "APPROVE"
    return "## Issues\n" + ("\n".join(lines) or "- none") + f"\nVERDICT: {verdict}"


def minor_issues(report: str) -> int:
    """Số lỗi nhẹ reviewer ghi lại: không chặn duyệt, để Claude tự quyết có sửa hay không."""
    return sum(line.lstrip().startswith("- [minor]") for line in report.splitlines())


def reviewer_approved(report: str) -> bool | None:
    """True/False theo dòng VERDICT cuối cùng; None nếu reviewer không ghi VERDICT.

    Bỏ qua ký tự trang trí (`**VERDICT: APPROVE**`, `## VERDICT: ...`). Chỉ duyệt khi kết luận đúng là
    APPROVE/APPROVED: "NOT APPROVED", "DISAPPROVE", "APPROVE after fixing X" đều là chưa duyệt.
    """
    for line in reversed(report.strip().splitlines()):
        words = re.findall(r"[A-Z]+", line.upper())
        if words[:1] == ["VERDICT"] and len(words) > 1:
            return words[1:] in (["APPROVE"], ["APPROVED"])
    return None


_TEST_DIRS = {"__tests__", "spec", "specs", "testdata", "e2e", "cypress"}
# "tests", "MyApp.Tests" / "MyApp.UnitTests" (.NET), "integration-tests"
_TEST_DIR = re.compile(r"(^|[._-])(unit|integration|functional|acceptance)?tests?$")
# "FooTest" (Java, Kotlin, PHP), "FooTests" (C#, Swift). Phân biệt hoa thường: "latest", "contest" không phải test.
_CAMEL_TEST = re.compile(r"[A-Za-z0-9]Tests?$")


def is_test_path(path: str) -> bool:
    """Đoán file có phải file test không, theo quy ước đặt tên phổ biến của nhiều ngôn ngữ."""
    *dirs, name = path.replace("\\", "/").split("/")
    if any(d.lower() in _TEST_DIRS or _TEST_DIR.search(d.lower()) or _CAMEL_TEST.search(d) for d in dirs):
        return True
    stem = name.rsplit(".", 1)[0]
    if _CAMEL_TEST.search(stem):
        return True
    name, stem = name.lower(), stem.lower()
    return (
        name.startswith("test_")
        or stem.endswith(("_test", "_tests", "_spec"))
        or stem in ("test", "tests", "conftest")
        or any(mark in name for mark in (".test.", ".spec.", ".cy."))
    )
