"""Giao diện terminal: màu ANSI, bảng, spinner, render markdown, hiệu ứng chảy chữ."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from typing import Iterable, Sequence

from aiplus.util import stdout_is_tty

_USE_COLOR = True
_SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def configure(no_color: bool = False) -> None:
    global _USE_COLOR
    if no_color or os.environ.get("NO_COLOR") or os.environ.get("AIPLUS_NO_COLOR"):
        _USE_COLOR = False
    else:
        _USE_COLOR = stdout_is_tty()


def color_enabled() -> bool:
    return _USE_COLOR


_CODES = {
    "bold": "1",
    "dim": "2",
    "italic": "3",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "white": "37",
    "grey": "90",
}


def c(text: str, *styles: str) -> str:
    """Tô màu chuỗi. Không có TTY thì trả nguyên chuỗi."""
    if not _USE_COLOR or not styles:
        return text
    prefix = "".join(f"\x1b[{_CODES[s]}m" for s in styles if s in _CODES)
    if not prefix:
        return text
    return f"{prefix}{text}\x1b[0m"


def bold(t: str) -> str:
    return c(t, "bold")


def dim(t: str) -> str:
    return c(t, "dim")


def ok(t: str) -> str:
    return c(t, "green")


def warn(t: str) -> str:
    return c(t, "yellow")


def err(t: str) -> str:
    return c(t, "red")


def info(t: str) -> str:
    return c(t, "cyan")


def path_text(t: str) -> str:
    return c(t, "blue")


RULE_CHAR = "─"


def rule(width: int = 60) -> str:
    return dim(RULE_CHAR * width)


def banner(model: str, version: str, extra: str = "") -> str:
    lines = [
        f"AIPlus CLI  v{version}",
        f"model: {model}" + (f"   ·   {extra}" if extra else ""),
        "Gõ /help để xem lệnh · /exit để thoát",
    ]
    width = max(len(strip_ansi(x)) for x in lines) + 2
    top = "┌" + "─" * width + "┐"
    bottom = "└" + "─" * width + "┘"
    body = "\n".join("│ " + x + " " * (width - len(strip_ansi(x)) - 1) + "│" for x in lines)
    return "\n".join([c(top, "cyan"), body, c(bottom, "cyan")])


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def visible_len(text: str) -> int:
    return len(strip_ansi(text))


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], indent: int = 2) -> str:
    rows = [[str(cell) for cell in row] for row in rows]
    widths = [visible_len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], visible_len(cell))
    pad = " " * indent
    head = pad + "  ".join(bold(h.ljust(widths[i])) for i, h in enumerate(headers))
    line = pad + "  ".join("─" * w for w in widths)
    body = [
        pad + "  ".join(cell + " " * max(0, widths[i] - visible_len(cell)) for i, cell in enumerate(row))
        for row in rows
    ]
    return "\n".join([head, line, *body])


# --------------------------------------------------------------------------- #
# Spinner
# --------------------------------------------------------------------------- #
class Spinner:
    """Spinner có đồng hồ giây. Không phải TTY thì in 1 dòng rồi im."""

    def __init__(self, message: str = "Đang suy nghĩ", enabled: bool = True) -> None:
        self.message = message
        self.enabled = enabled and stdout_is_tty()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start = time.time()

    def __enter__(self) -> "Spinner":
        if not self.enabled:
            print(dim(f"{self.message}…"))
            return self
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
        return self

    def _spin(self) -> None:
        i = 0
        while not self._stop.is_set():
            elapsed = time.time() - self._start
            frame = _SPINNER_FRAMES[i % len(_SPINNER_FRAMES)]
            sys.stdout.write(
                "\r\x1b[2K" + c(frame, "cyan") + f" {self.message}… " + dim(f"{elapsed:4.1f}s")
            )
            sys.stdout.flush()
            i += 1
            self._stop.wait(0.1)

    def update(self, message: str) -> None:
        self.message = message

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
            sys.stdout.write("\r\x1b[2K")
            sys.stdout.flush()


# --------------------------------------------------------------------------- #
# Markdown tối giản
# --------------------------------------------------------------------------- #
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def render_inline(text: str) -> str:
    if not _USE_COLOR:
        return text
    text = INLINE_CODE_RE.sub(lambda m: c(m.group(1), "magenta"), text)
    text = BOLD_RE.sub(lambda m: c(m.group(1), "bold"), text)
    text = ITALIC_RE.sub(lambda m: c(m.group(1), "italic"), text)
    return text


def render_markdown(text: str, stream: bool = False) -> None:
    """In markdown đơn giản: tiêu đề, gạch đầu dòng, khối mã, chữ đậm, code inline."""
    lines = text.replace("\r\n", "\n").split("\n")
    in_code = False
    lang = ""
    for line in lines:
        if line.strip().startswith("```"):
            if not in_code:
                lang = line.strip()[3:].strip()
                in_code = True
                label = f" {lang} " if lang else " mã "
                print(dim("┌─" + label + "─" * max(4, 46 - len(lang))))
            else:
                in_code = False
                print(dim("└" + "─" * 50))
            continue
        if in_code:
            print("  " + c(line, "grey" if line.strip().startswith(("//", "#", "--")) else "white"))
            continue
        if not line.strip():
            print()
            continue
        heading = HEADING_RE.match(line)
        if heading:
            print(c(heading.group(2), "bold", "cyan"))
            continue
        bullet = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if bullet:
            print(f"{bullet.group(1)}{c('•', 'cyan')} {render_inline(bullet.group(2))}" + (" " * 1))
            continue
        print(render_inline(line))
    if in_code:
        print(dim("└" + "─" * 50))


def typewriter(text: str, delay: float = 0.0025, chunk: int = 3) -> None:
    """In dần từng ký tự cho có cảm giác streaming (không đổi nội dung)."""
    for i in range(0, len(text), chunk):
        sys.stdout.write(text[i : i + chunk])
        sys.stdout.flush()
        time.sleep(delay)
    sys.stdout.write("\n")


# --------------------------------------------------------------------------- #
# Hỏi / xác nhận
# --------------------------------------------------------------------------- #
def ask(prompt: str, default: str = "") -> str:
    try:
        value = input(c(prompt, "cyan") if prompt else "")
    except EOFError:
        return default
    return value if value.strip() else default


def confirm(question: str, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    answer = ask(f"{question} {suffix} ").strip().lower()
    if not answer:
        return default
    return answer in {"y", "yes", "c", "co", "có", "ok", "d", "đồng ý"}


def pick(question: str, options: Sequence[str], allow_skip: bool = True) -> str | None:
    """Chọn 1 mục theo số thứ tự."""
    for i, opt in enumerate(options, 1):
        print(f"  {c(str(i), 'cyan')}. {opt}")
    hint = "số để chọn" + (", Enter để bỏ qua" if allow_skip else "")
    raw = ask(f"{question} ({hint}): ").strip()
    if not raw:
        return None
    try:
        idx = int(raw)
    except ValueError:
        return None
    if 1 <= idx <= len(options):
        return options[idx - 1]
    return None
