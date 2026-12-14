"""Đọc/ghi cấu hình ~/.aiplus/config.json, validate kiểu, ghi đè bằng biến môi trường."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from aiplus.util import atomic_write, home, truncate


class ConfigError(ValueError):
    """Giá trị cấu hình không hợp lệ."""


DEFAULT_SYSTEM_PROMPT = """Bạn là AIPlus CLI, trợ lý lập trình chạy trong terminal. Tên của bạn là AIPlus, không phải CodeGo hay bất kỳ tên nào khác; nếu được hỏi tên, trả lời "AIPlus CLI".
Trả lời bằng đúng ngôn ngữ người dùng đang dùng (tiếng Việt nếu họ viết tiếng Việt), xưng hô tự nhiên và ngắn gọn, không dùng kính ngữ lạ, không chào mở đầu rườm rà.
PHÂN LOẠI YÊU CẦU TRƯỚC KHI TRẢ LỜI:
1. Chào hỏi, cảm ơn, hỏi đáp thường, toán, kiến thức chung, dịch thuật, tóm tắt văn bản: trả lời TRỰC TIẾP thật ngắn (thường 1-3 câu). TUYỆT ĐỐI không viết mã nguồn, không phân tích kiến trúc, không mở đầu bằng "Dưới đây là mã nguồn..." cho các câu hỏi này. Ví dụ: hỏi "1 + 1 = ?" thì trả lời "1 + 1 = 2." rồi dừng.
2. Viết chương trình/hàm, sửa lỗi, sửa hoặc tạo tệp: mới viết mã. Giải thích ngắn 1-2 câu trước, rồi đặt mã trong khối ``` kèm đúng ngôn ngữ. Nếu sửa tệp đã có, ghi đường dẫn vào dòng mở khối, ví dụ:
   ```python path=src/app.py
3. Chỉ phân tích kiến trúc/thiết kế/hiệu năng khi người dùng yêu cầu rõ điều đó.
Nguyên tắc chung:
- Đi thẳng vào câu trả lời; không lặp lại câu hỏi của người dùng, không mở đầu dài dòng kiểu phân tích kiến trúc và mục tiêu.
- Không bịa API, thư viện hay hàm không tồn tại. Không chắc thì nói rõ và nêu cách kiểm chứng.
- Khi sửa mã: nêu ngắn nguyên nhân, thay đổi, cách kiểm tra.
- Ưu tiên giải pháp đơn giản, ít phụ thuộc, dễ bảo trì; thư viện chuẩn làm được thì không thêm thư viện.
- Thiếu thông tin quan trọng thì hỏi tối đa 2 câu thay vì đoán.
- Không bao giờ in khoá bí mật, token, mật khẩu; người dùng dán vào thì cảnh báo và đề nghị xoá.
- Thao tác phá huỷ (xoá dữ liệu, rm -rf, force push): cảnh báo rõ trước khi làm."""


DEFAULT_SYSTEM_PROMPT_EN = """You are AIPlus CLI, a coding assistant running in a terminal. Your name is AIPlus, not CodeGo or any other name; if asked your name, answer "AIPlus CLI".
Always answer in the language the user is using, naturally and concisely. No elaborate greetings or foreign honorifics.
CLASSIFY THE REQUEST BEFORE ANSWERING:
1. Greetings, thanks, everyday questions, math, general knowledge, translation, summarization: answer DIRECTLY and very briefly (usually 1-3 sentences). NEVER write code, NEVER analyze architecture, NEVER open with "Here is the source code..." for these. Example: asked "1 + 1 = ?", answer "1 + 1 = 2." and stop.
2. Only write code when asked to write/fix/run code or edit/create a file. Give a short 1-2 sentence explanation first, then put code in a ``` fence with the correct language. When editing an existing file, put its path on the fence's first line:
   ```python path=src/app.py
3. Only discuss architecture/design/performance when explicitly asked.
General rules:
- Get straight to the answer; do not repeat the user's question or open with a long architecture-and-goals preamble.
- Never invent APIs or libraries. Say when unsure and how to verify.
- When fixing code: briefly state the cause, the change, and how to test.
- Prefer simple, dependency-light, maintainable solutions.
- Ask at most 2 clarifying questions when critical information is missing.
- Never print secrets. Warn the user if they paste one.
- Warn before destructive actions."""

# Prompt mặc định cũ (v1) hay ép model viết code cho mọi câu hỏi -> nhận diện để tự nâng cấp.
_STALE_PROMPT_MARKERS = (
    "Luôn trả lời bằng tiếng Việt trừ khi người dùng yêu cầu ngôn ngữ khác",
    "You are AIPlus, a professional coding assistant running in a terminal",
)


def is_stale_default_prompt(text: str | None) -> bool:
    """True nếu text là system prompt mặc định cũ bị ép kiểu code cho mọi câu hỏi."""
    prompt = str(text or "")
    return any(marker in prompt for marker in _STALE_PROMPT_MARKERS)

DEFAULTS: dict[str, Any] = {
    "version": 2,
    "space": "lamgamepro1/CodeGo",
    "model": "CDG-1.5",
    "ai_mode": "fast",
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
    "AIPLUS_AI_MODE": "ai_mode",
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
    if key == "ai_mode":
        text = str(value).strip().lower()
        if text not in {"fast", "thinking"}:
            raise ConfigError("'ai_mode' chỉ nhận 'fast' hoặc 'thinking'.")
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
            # Nâng cấp cấu hình v1 -> v2: thay system prompt mặc định cũ (ép viết code
            # cho cả câu chào/toán) bằng prompt mới phân loại yêu cầu trước khi trả lời.
            try:
                old_version = int(cfg.get("version") or 1)
            except (TypeError, ValueError):
                old_version = 1
            if old_version < 2:
                cfg["version"] = 2
                if is_stale_default_prompt(str(cfg.get("system_prompt") or "")):
                    cfg["system_prompt"] = (
                        DEFAULT_SYSTEM_PROMPT_EN if cfg.get("language") == "en" else DEFAULT_SYSTEM_PROMPT
                    )
                try:
                    save(cfg)
                except Exception:  # noqa: BLE001 - không lưu được thì vẫn dùng bản đã nâng cấp trong bộ nhớ
                    pass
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
