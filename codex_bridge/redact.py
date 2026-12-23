"""Che khoá bí mật (API key, token, mật khẩu, private key) trước khi ghi log, ghi trang plan-view hay trả về cho Claude.

Chỉ nhận ra các dạng phổ biến, để đỡ lộ do sơ ý: không thay cho việc giữ khoá ngoài code.
Không dùng cho diff gửi reviewer và diff của `codex_review_*`: ở đó phải thấy đúng nội dung code.
Chỉ dùng thư viện chuẩn, vì scripts/plan_touch.py chạy bằng Python ngoài .venv cũng import file này.
"""

from __future__ import annotations

import re

MARK = "[REDACTED]"

# Khoá có dạng riêng: che cả chuỗi. Mọi số lần lặp trước một điều kiện đều có trần, để output lạ không làm regex chạy mãi.
_TOKENS = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----"
    r"(?:(?:[^-]|-(?!----)){0,10000}-{5,6}END [A-Z ]{0,40}PRIVATE KEY-----|(?:[\s+-]{0,10}[A-Za-z0-9/+=]{40,200}){0,200})"
    r"|\bsk-(?=[A-Za-z0-9_-]{0,100}\d)[A-Za-z0-9_-]{20,}"  # OpenAI, Anthropic; có chữ số để chừa tên class CSS "sk-..."
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}"
    r"|\bAIza[A-Za-z0-9_-]{30,}"  # Google
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"  # AWS
    r"|\bxox[abeoprs]-[A-Za-z0-9-]{10,}"  # Slack
    r"|\beyJ[A-Za-z0-9_-]{10,2000}\.eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,}"  # JWT
)

_NAME = r"(?:api_?key|secret(?:_?key)?|access_?key|private_?key|(?:access|auth|refresh|bot|api)_?token|password|passwd)"
# Giữ phần đầu (nhóm 1), chỉ che giá trị.
_VALUES = [
    re.compile(r"(?i)(\bbearer\s{1,5})(?=[\w.~+/-]{0,100}\d)[\w.~+/-]{20,}=*"),
    re.compile(r"""(://[^\s:/@"'\\]{0,200}:)[^\s/@"'\\]{3,200}(?=@)"""),  # postgres://user:mật-khẩu@host
    # "api_key": "..."  API_KEY='...'  (kể cả dấu nháy đã escape trong JSON). Bỏ qua chỗ điền "${X}", "{{x}}", "<x>".
    re.compile(rf"""(?i)({_NAME}\\?["']?\s{{0,5}}[:=]\s{{0,5}}\\?["'])(?![$<{{%])[^"'\\\s]{{8,500}}(?=\\?["'])"""),
    # .env: OPENAI_API_KEY=abc... (chữ hoa, không khoảng trắng); bỏ qua code như SECRET_KEY=os.environ["X"].
    re.compile(
        r"((?:API_?KEY|SECRET(?:_?KEY)?|ACCESS_?KEY|PRIVATE_?KEY|TOKEN|PASSWORD|PASSWD)=)"
        r"""(?!(?:os|process|settings|config|env)\.)[^\s"'`\\,;(){}\[\]<>$]{8,500}(?![(\[{])"""
    ),
    # YAML: "  password: abc..." chiếm cả dòng (dòng diff có thêm +/-).
    re.compile(rf"""(?im)(^[ \t+-]{{0,40}}[\w.-]{{0,60}}?{_NAME}:[ \t]{{1,5}})[^\s"'`\\,;(){{}}\[\]<>$|]{{8,500}}(?=[ \t]*\r?$)"""),
]


def redact(text):
    """Thay khoá bí mật bằng `[REDACTED]`. Không phải chuỗi thì trả nguyên."""
    if not isinstance(text, str) or not text:
        return text
    text = _TOKENS.sub(MARK, text)
    for pattern in _VALUES:
        text = pattern.sub(rf"\g<1>{MARK}", text)
    return text
