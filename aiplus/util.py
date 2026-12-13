"""Tiện ích dùng chung: đường dẫn, thời gian, kích thước, retry, ghi tệp an toàn."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")

APP_NAME = "aiplus"


# --------------------------------------------------------------------------- #
# Đường dẫn & thư mục
# --------------------------------------------------------------------------- #
def home() -> Path:
    """Thư mục dữ liệu của AIPlus (~/.aiplus hoặc $AIPLUS_HOME)."""
    raw = os.environ.get("AIPLUS_HOME", "").strip()
    base = Path(raw).expanduser() if raw else Path.home() / ".aiplus"
    base.mkdir(parents=True, exist_ok=True)
    return base


def sub(name: str, *parts: str) -> Path:
    """Thư mục con trong ~/.aiplus, tự tạo."""
    p = home() / name
    if parts:
        p = p.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def sessions_dir() -> Path:
    return sub("sessions")


def backups_dir() -> Path:
    return sub("backups")


def cache_dir() -> Path:
    return sub("cache")


def log_dir() -> Path:
    return sub("log")


# --------------------------------------------------------------------------- #
# Định dạng
# --------------------------------------------------------------------------- #
def human_bytes(n: float) -> str:
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB"):
        n /= 1024.0
        if n < 1024:
            return f"{n:.1f} {unit}"
    return f"{n:.1f} TB"


def estimate_tokens(text: str) -> int:
    """Ước lượng token thô: ~4 ký tự / token."""
    return max(0, len(text) // 4)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def pretty_time(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso)
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return iso


def slugify(text: str, max_words: int = 4, max_len: int = 40) -> str:
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = re.sub(r"[^a-zA-Z0-9\s-]", " ", text).strip().lower()
    words = text.split()[:max_words]
    slug = "-".join(words)[:max_len].strip("-")
    return slug or "phien"


def truncate(text: str, limit: int = 400, note: str = "\n… (đã cắt bớt)") -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + note


# --------------------------------------------------------------------------- #
# Đọc / ghi tệp
# --------------------------------------------------------------------------- #
def atomic_write(path: Path, data: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".aiplus.tmp")
    with open(tmp, "w", encoding=encoding, newline="\n") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def is_binary(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            chunk = fh.read(4096)
    except OSError:
        return True
    return b"\x00" in chunk


def read_text(path: Path, limit: int | None = None) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        if limit is None:
            return fh.read()
        return fh.read(limit)


def safe_rel(path: Path, root: Path | None = None) -> str:
    try:
        return str(path.resolve().relative_to((root or Path.cwd()).resolve())).replace("\\", "/")
    except Exception:
        return str(path).replace("\\", "/")


# --------------------------------------------------------------------------- #
# Chờ / retry / timeout
# --------------------------------------------------------------------------- #
def call_with_timeout(fn: Callable[[], T], timeout: float) -> T:
    """Gọi fn trong thread, ném TimeoutError nếu quá hạn (thread được để chạy nốt)."""
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - chuyển nguyên lỗi cho luồng chính
            box["error"] = exc

    th = threading.Thread(target=runner, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise TimeoutError(f"quá {int(timeout)} giây")
    if "error" in box:
        raise box["error"]
    return box["value"]  # type: ignore[return-value]


def backoff_delays(times: int, first: float = 2.0, growth: float = 2.5) -> list[float]:
    return [round(first * (growth ** i), 1) for i in range(max(0, times - 1))]


# --------------------------------------------------------------------------- #
# Shell
# --------------------------------------------------------------------------- #
def which(cmd: str) -> str | None:
    from shutil import which as _which

    return _which(cmd)


def run_command(cmd: str, cwd: Path | None = None, timeout: int = 120) -> tuple[int, str]:
    """Chạy lệnh hệ thống, trả (mã thoát, đầu ra gộp)."""
    shell = True
    try:
        proc = subprocess.run(  # noqa: S602 - người dùng chủ động gọi
            cmd,
            shell=shell,
            cwd=str(cwd or Path.cwd()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, out.strip()
    except subprocess.TimeoutExpired:
        return 124, f"Lệnh vượt quá {timeout} giây và đã bị dừng."
    except Exception as exc:  # noqa: BLE001
        return 1, f"Không chạy được lệnh: {exc}"


# --------------------------------------------------------------------------- #
# Console
# --------------------------------------------------------------------------- #
def setup_console() -> None:
    """UTF-8 + bật ANSI trên Windows 10+."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass


def stdout_is_tty() -> bool:
    try:
        return sys.stdout.isatty()
    except Exception:
        return False


def eprint(*args: Any) -> None:
    print(*args, file=sys.stderr)
