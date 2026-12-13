"""Đọc/ghi cấu hình ~/.aiplus/config.json, validate kiểu, ghi đè bằng biến môi trường."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from aiplus.util import atomic_write, home, truncate


class ConfigError(ValueError):
    """Giá trị cấu hình không hợp lệ."""


DEFAULT_SYSTEM_PROMPT = """Bạn là AIPlus, trợ lý lập trình chuyên nghiệp chạy trong terminal.
Luôn trả lời bằng tiếng Việt trừ khi người dùng yêu cầu ngôn ngữ khác.
Nguyên tắc:
1. Trả lời ngắn gọn, đi thẳng vào vấn đề; giải thích ngắn trước, code sau.
2. Mọi đoạn mã phải nằm trong khối ``` kèm đúng ngôn ngữ. Nếu sửa một tệp đã có, ghi rõ đường dẫn ngay dòng đầu khối theo dạng:
   ```ts path=src/app.ts
3. Không bịa API, thư viện hay hàm không tồn tại. Nếu không chắc, nói rõ là không chắc và đề xuất cách kiểm chứng.
4. Khi sửa code, nêu rõ: nguyên nhân lỗi, thay đổi gì, ảnh hưởng gì, cách kiểm tra.
5. Ưu tiên giải pháp đơn giản, ít phụ thuộc, dễ bảo trì. Không thêm thư viện nếu thư viện chuẩn làm được.
6. Nếu yêu cầu thiếu thông tin quan trọng, hỏi lại tối đa 2 câu thay vì đoán.
7. Không bao giờ in khoá bí mật, token, mật khẩu. Nếu người dùng dán vào, cảnh báo và đề nghị xoá.
8. Nếu người dùng yêu cầu thao tác phá huỷ (xoá dữ liệu, rm -rf, force push), cảnh báo rõ trước khi làm."""


DEFAULT_SYSTEM_PROMPT_EN = """You are AIPlus, a professional coding assistant running in a terminal.
Always answer in the user's language.
Rules:
1. Be concise: short explanation first, then code.
2. Always fence code blocks with the correct language. When editing an existing file, put its path on the first line of the fence:
   ```ts path=src/app.ts
3. Never invent APIs or libraries. Say when you are unsure and how to verify.
4. When fixing code, state the root cause, the change, the impact, and how to test.
5. Prefer simple, dependency-light, maintainable solutions.
6. Ask at most 2 clarifying questions when critical information is missing.
7. Never print secrets. Warn the user if they paste one.
8. Warn before destructive actions."""

DEFAULTS: dict[str, Any] = {
    "version": 1,
    "space": "lamgamepro1/CodeGo",
    "model": "CDG-1.5",
    "extra_instruction": "",
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "temperature": 0.7,
    "top_p": 0.95,
    "repetition_penalty": 1.1,
    "show_stats": False,
    "max_context_chars": 60000,
    "max_file_bytes": 262144,
    "stream": True,
    "auto_apply": False,
    "confirm_shell": True,
    "confirm_write": True,
    "language": "vi",
    "request_timeout": 180,
    "retries": 3,
    "log_level": "info",
    "hf_token": "",
    "ignore": [
        ".git",
        "node_modules",
        "dist",
        "build",
        ".venv",
        "venv",
        "__pycache__",
        ".next",
        "target",
        "vendor",
        "*.lock",
        "*.min.js",
        ".aiplus",
        ".idea",
        ".vscode",
        "*.egg-info",
    ],
}

# (kiểu, min, max) cho các khoá số
NUMERIC_RULES: dict[str, tuple[str, float, float]] = {
    "temperature": ("float", 0.0, 2.0),
    "top_p": ("float", 0.0, 1.0),
    "repetition_penalty": ("float", 0.5, 2.0),
    "max_context_chars": ("int", 1000, 500000),
    "max_file_bytes": ("int", 1024, 5_000_000),
    "request_timeout": ("int", 10, 900),
    "retries": ("int", 0, 6),
    "version": ("int", 1, 99),
}

ENV_KEYS = {
    "AIPLUS_SPACE": "space",
    "AIPLUS_MODEL": "model",
    "AIPLUS_TEMPERATURE": "temperature",
    "AIPLUS_TOP_P": "top_p",
    "AIPLUS_REP": "repetition_penalty",
    "AIPLUS_LANG": "language",
    "AIPLUS_TIMEOUT": "request_timeout",
}

SECRET_KEYS = {"hf_token"}


def config_path() -> Path:
    return home() / "config.json"


def mask(secret: str) -> str:
    if not secret:
        return "(chưa đặt)"
    if len(secret) <= 4:
        return "****"
    return "****" + secret[-4:]


def _coerce(key: str, value: Any) -> Any:
    if key in NUMERIC_RULES:
        kind, lo, hi = NUMERIC_RULES[key]
        try:
            num = float(value) if kind == "float" else int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"'{key}' phải là số ({kind}).") from exc
        if not (lo <= num <= hi):
            raise ConfigError(f"'{key}' phải nằm trong khoảng {lo}–{hi} (bạn nhập {value}).")
        return num
    if key == "show_stats" or key in {"auto_apply", "confirm_shell", "confirm_write", "stream"}:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y", "on", "bat", "bật"}:
            return True
        if text in {"0", "false", "no", "n", "off", "tat", "tắt"}:
            return False
        raise ConfigError(f"'{key}' chỉ nhận true/false (bạn nhập {value}).")
    if key == "ignore":
        if isinstance(value, list):
            return [str(v) for v in value]
        return [part.strip() for part in str(value).split(",") if part.strip()]
    if key == "language":
        text = str(value).strip().lower()
        if text not in {"vi", "en"}:
            raise ConfigError("'language' chỉ nhận 'vi' hoặc 'en'.")
        return text
    return value if isinstance(value, str) else str(value)


def validate(key: str, value: Any) -> Any:
    if key not in DEFAULTS:
        raise ConfigError(f"Không có khoá cấu hình '{key}'. Xem: aiplus config list")
    return _coerce(key, value)


def load(create: bool = True) -> dict[str, Any]:
    path = config_path()
    cfg = dict(DEFAULTS)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict):
            for key, value in data.items():
                if key in DEFAULTS:
                    try:
                        cfg[key] = validate(key, value)
                    except ConfigError:
                        cfg[key] = DEFAULTS[key]
    elif create:
        save(cfg)
    return cfg


def save(cfg: dict[str, Any]) -> None:
    payload = {key: cfg.get(key, DEFAULTS[key]) for key in DEFAULTS}
    atomic_write(config_path(), json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def get(key: str) -> Any:
    return load().get(key)


def set_value(key: str, raw: Any) -> Any:
    cfg = load()
    value = validate(key, raw)
    cfg[key] = value
    save(cfg)
    return value


def unset(key: str) -> Any:
    cfg = load()
    if key not in DEFAULTS:
        raise ConfigError(f"Không có khoá cấu hình '{key}'.")
    cfg[key] = "" if isinstance(DEFAULTS[key], str) else DEFAULTS[key]
    save(cfg)
    return cfg[key]


def apply_env(cfg: dict[str, Any]) -> dict[str, Any]:
    out = dict(cfg)
    for env_key, cfg_key in ENV_KEYS.items():
        raw = os.environ.get(env_key)
        if raw is None or not raw.strip():
            continue
        try:
            out[cfg_key] = validate(cfg_key, raw)
        except ConfigError:
            pass
    return out


def resolved() -> dict[str, Any]:
    """Cấu hình sau khi áp dụng biến môi trường."""
    return apply_env(load())


# --------------------------------------------------------------------------- #
# Token
# --------------------------------------------------------------------------- #
def get_token() -> str:
    env = os.environ.get("AIPLUS_HF_TOKEN", "").strip()
    if env:
        return env
    return str(load().get("hf_token") or "").strip()


def set_token(token: str) -> None:
    cfg = load()
    cfg["hf_token"] = token.strip()
    save(cfg)


def clear_token() -> None:
    set_token("")


# --------------------------------------------------------------------------- #
# Hiển thị
# --------------------------------------------------------------------------- #
def describe(cfg: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    cfg = cfg or load()
    rows: list[tuple[str, str]] = []
    for key in DEFAULTS:
        value = cfg.get(key)
        if key in SECRET_KEYS:
            shown = mask(str(value or ""))
        elif key == "ignore":
            shown = ", ".join(value) if isinstance(value, list) else str(value)
        elif key == "system_prompt":
            shown = truncate(str(value).replace("\n", " "), 60, "…")
        else:
            shown = str(value)
        rows.append((key, shown))
    return rows
