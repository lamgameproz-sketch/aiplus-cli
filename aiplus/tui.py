"""Giao diện fullscreen kiểu OpenCode TUI (prompt_toolkit + rich) cho AIPlus CLI.

Luồng khởi chạy của `aiplus` (khi chạy trong terminal thật):

    1. Khởi động background service (aiplus.server) ở 127.0.0.1:4096 nếu chưa có.
    2. Mở giao diện fullscreen nền đen: logo lớn khi chưa có gì, khung hội thoại
       cuộn được, ô nhập có khung viền, thanh trạng thái kiểu OpenCode,
       bảng lệnh Ctrl+P, gợi ý lệnh "/" và lịch sử mũi tên lên/xuống.
    3. Mọi lượt chat gửi qua service (1 kết nối AI duy nhất), có spinner "đang
       suy nghĩ" luôn vẽ lại, câu trả lời hiện dần rồi render Markdown có màu.

Phím: Enter gửi · Alt+Enter xuống dòng · Esc huỷ · Ctrl+L xoá màn hình ·
Ctrl+Y copy câu trả lời gần nhất · Ctrl+P bảng lệnh · PageUp/PageDown cuộn ·
Ctrl+C 2 lần để thoát.

Không có terminal thật (pipe/file) hoặc thiếu prompt_toolkit -> dùng lại chat
dòng lệnh cũ (`aiplus chat --plain`).
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from aiplus import __version__, ui

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4096
MAX_CONVO_LINES = 2000
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

SLASH_HELP: dict[str, str] = {
    "/help": "Xem tất cả lệnh của giao diện",
    "/exit (/quit)": "Thoát giao diện (service nền vẫn chạy)",
    "/clear": "Xoá màn hình hội thoại",
    "/new": "Bắt đầu hội thoại mới (lưu phiên cũ lại trước)",
    "/switch [tên]": "Chuyển sang cuộc hội thoại khác (không tên: mở danh sách)",
    "/rename <tên>": "Đổi tên cuộc hội thoại hiện tại",
    "/delete <tên>": "Xoá một cuộc hội thoại đã lưu",
    "/save": "Lưu cuộc hội thoại ngay",
    "/model [tên]": "Xem/đổi model đang dùng",
    "/models": "Liệt kê model lấy từ Space (/list_models)",
    "/mode [build|plan|ask]": "Chế độ AI: build=sửa được, plan=chỉ lập kế hoạch, ask=hỏi đáp thuần",
    "/fast": "Chế độ AI Fast: trả lời nhanh, prompt ngắn",
    "/thinking": "Chế độ AI Thinking: suy luận kỹ, prompt đầy đủ",
    "/aimode [fast|thinking]": "Xem/đổi chế độ AI (ctrl+x a chuyển nhanh)",
    "/run <lệnh>": "Chạy lệnh shell thật trên máy (hoặc gõ !lệnh)",
    "/agent <mục tiêu>": "AI tự đọc/sửa tệp và chạy lệnh trên máy, xác nhận từng bước",
    "/apply": "Ghi các khối mã có đường dẫn trong câu trả lời gần nhất (duyệt diff trước)",
    "/undo": "Khôi phục lần ghi tệp gần nhất",
    "/grep <mẫu>": "Tìm regex trong mã nguồn thư mục hiện tại",
    "/attach <tệp>": "Đính kèm ảnh/tệp vào tin nhắn tiếp theo (lặp được)",
    "/detach": "Bỏ hết tệp đính kèm",
    "/copy": "Copy câu trả lời gần nhất vào clipboard",
    "/stats": "Thống kê service và phiên hiện tại",
    "/service": "Thông tin background service (địa chỉ, pid, thời gian chạy)",
    "/theme": "Đổi giao diện Sáng/Tối",
    "/cd <thư mục>": "Đổi thư mục làm việc",
    "/pwd": "In thư mục làm việc hiện tại",
    "/ls [thư mục]": "Cây thư mục 2 cấp",
    "/open <tệp>": "In nội dung tệp kèm số dòng",
    "/export [tệp.md]": "Xuất hội thoại ra Markdown",
    "/sessions": "Liệt kê phiên đã lưu",
    "/doctor": "Chẩn đoán nhanh môi trường",
    "/version": "Phiên bản AIPlus CLI",
}

# Lệnh chạy được ngay không cần tham số (dùng cho bảng lệnh Ctrl+P).
NO_ARG_COMMANDS = {"/help", "/clear", "/new", "/models", "/stats", "/service", "/theme", "/pwd",
                   "/sessions", "/doctor", "/version", "/copy", "/exit", "/detach", "/save",
                   "/fast", "/thinking", "/aimode", "/apply", "/undo"}

PALETTE: dict[str, dict[str, str]] = {
    "dark": {
        "conversation": "bg:#000000 #e4e4e7",
        "topbar": "bg:#000000 #a1a1aa",
        "topbar_title": "bg:#18181b #fafafa bold",
        "status": "bg:#000000 #a1a1aa",
        "status_mode": "bg:#000000 #60a5fa bold",
        "status_key": "bg:#000000 #e4e4e7",
        "bottombar": "bg:#000000 #71717a",
        "input": "bg:#000000 #fafafa",
        "prompt": "bg:#000000 #a3e635 bold",
        "hint": "bg:#000000 #71717a",
        "frame.border": "bg:#000000 #3f3f46",
        "palette": "bg:#18181b #e4e4e7",
        "palette.title": "bg:#18181b #fafafa bold",
        "palette.selected": "bg:#27272a #fafafa bold",
        "palette.key": "bg:#18181b #a3e635",
        "hero": "bg:#000000 #fafafa",
        "hero_dim": "bg:#000000 #52525b",
    },
    "light": {
        "conversation": "bg:#fafafa #18181b",
        "topbar": "bg:#fafafa #52525b",
        "topbar_title": "bg:#e4e4e7 #18181b bold",
        "status": "bg:#fafafa #52525b",
        "status_mode": "bg:#fafafa #2563eb bold",
        "status_key": "bg:#fafafa #18181b",
        "bottombar": "bg:#fafafa #a1a1aa",
        "input": "bg:#fafafa #18181b",
        "prompt": "bg:#fafafa #15803d bold",
        "hint": "bg:#fafafa #a1a1aa",
        "frame.border": "bg:#fafafa #d4d4d8",
        "palette": "bg:#ffffff #27272a",
        "palette.title": "bg:#ffffff #18181b bold",
        "palette.selected": "bg:#e4e4e7 #18181b bold",
        "palette.key": "bg:#ffffff #15803d",
        "hero": "bg:#fafafa #18181b",
        "hero_dim": "bg:#fafafa #a1a1aa",
    },
}


class ServiceError(RuntimeError):
    """Lỗi khi gọi background service, kèm thông điệp tiếng Việt."""


# --------------------------------------------------------------------------- #
# Tiện ích render (tách riêng để test được không cần terminal thật)
# --------------------------------------------------------------------------- #
def rich_to_ansi(renderable: Any, width: int | None = None) -> str:
    """Render một đối tượng rich thành chuỗi ANSI để hiển thị trong prompt_toolkit."""
    from rich.console import Console

    buf = io.StringIO()
    width = width or max(40, shutil.get_terminal_size((100, 30)).columns - 2)
    console = Console(
        file=buf, width=width, force_terminal=True, color_system="truecolor",
        legacy_windows=False, soft_wrap=True,
    )
    console.print(renderable, end="")
    return buf.getvalue()


def markdown_to_ansi(text: str, width: int | None = None) -> str:
    """Render Markdown (kèm highlight cú pháp cho khối code) thành ANSI."""
    from rich.markdown import Markdown

    return rich_to_ansi(Markdown(text, code_theme="monokai"), width=width)


def split_chunks(text: str) -> list[str]:
    """Chia câu trả lời thành các mẩu nhỏ (giữ khoảng trắng) để hiện dần như streaming."""
    return re.findall(r"\S+\s*|\s+", str(text)) or [""]


def trim_lines(text: str, max_lines: int = MAX_CONVO_LINES) -> str:
    """Giữ tối đa `max_lines` dòng cuối để màn hình không chậm dần khi chat dài."""
    lines = text.splitlines(keepends=True)
    if len(lines) <= max_lines:
        return text
    return "".join(lines[-max_lines:])


def copy_to_clipboard(text: str) -> bool:
    """Copy văn bản vào clipboard: tkinter -> PowerShell Set-Clipboard (Windows)."""
    if not text:
        return False
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
        return True
    except Exception:  # noqa: BLE001 - không có màn hình/tkinter thì thử cách khác
        pass
    if os.name == "nt":
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
                input=text.encode("utf-8"), check=True, timeout=15, capture_output=True,
            )
            return True
        except Exception:  # noqa: BLE001
            pass
    return False


LOGO_LETTERS: dict[str, list[str]] = {
    "A": [" █████ ", "██   ██", "███████", "██   ██", "██   ██"],
    "I": ["██████", "  ██  ", "  ██  ", "  ██  ", "██████"],
    "P": ["██████ ", "██   ██", "██████ ", "██     ", "██     "],
    "L": ["██     ", "██     ", "██     ", "██     ", "███████"],
    "U": ["██   ██", "██   ██", "██   ██", "██   ██", " █████ "],
    "S": [" ██████", "██     ", " █████ ", "     ██", "██████ "],
}


def logo_lines(word: str = "AIPlus") -> list[str]:
    """Logo chữ khối ASCII (mỗi chữ cái 5 dòng) dùng cho màn hình khởi đầu."""
    rows = [""] * 5
    for ch in word.upper():
        glyph = LOGO_LETTERS.get(ch)
        if glyph is None:
            continue
        for i in range(5):
            rows[i] += glyph[i] + " "
    return [row.rstrip() for row in rows]


# --------------------------------------------------------------------------- #
# Giao diện chính
# --------------------------------------------------------------------------- #
class AIPlusTUI:
    def __init__(
        self,
        cfg: dict[str, Any],
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        service: dict[str, Any] | None = None,
        cwd: Path | None = None,
    ) -> None:
        self.cfg = dict(cfg)
        self.host = host
        self.port = port
        self.service_info: dict[str, Any] = dict(service or {})
        self.cwd = Path(cwd or Path.cwd()).resolve()
        self.theme = "dark"
        self.mode = str(self.cfg.get("mode") or "build")
        self.ai_mode = str(self.cfg.get("ai_mode") or "fast")
        self.model = str(self.cfg.get("model") or "CDG-1.5")
        self.busy = False
        self.spin = 0
        self.message_count = 0
        self._busy_since = 0.0
        self._cancel_requested = False
        self._blocks: list[list[str]] = []  # [loại, nội dung ANSI]
        self._app: Any = None
        self._input_buffer: Any = None
        self._palette_buffer: Any = None
        self._palette_window: Any = None
        self._palette_query_window: Any = None
        self._input_window: Any = None
        self._conversation_pane: Any = None
        self._follow_tail = True
        self._lock = threading.Lock()
        self._pending_files: list[Path] = []
        self._last_reply_text = ""
        self._thinking_index: int | None = None
        self._pending_confirm: dict[str, Any] | None = None
        self.palette_open = False
        self.palette_index = 0
        # Phiên hội thoại: tab trên thanh đầu, lưu vào ~/.aiplus/sessions/*.json.
        from aiplus.session import SessionStore

        self.store = SessionStore()
        self.session: Any = None
        self.recent: list[str] = []
        self._store_lock = threading.Lock()

    # -- service HTTP ---------------------------------------------------- #
    def _url(self, path: str) -> str:
        return f"http://{self.host}:{self.port}{path}"

    def _request(self, path: str, payload: dict[str, Any] | None = None,
                 timeout: float = 30) -> dict[str, Any]:
        data = None
        headers = {"Accept": "application/json"}
        method = "GET"
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            method = "POST"
        req = urllib.request.Request(self._url(path), data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = str(json.loads(exc.read().decode("utf-8")).get("error") or "")
            except Exception:  # noqa: BLE001
                pass
            raise ServiceError(detail or f"Service trả lỗi HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ServiceError(
                f"Không kết nối được background service tại {self.host}:{self.port} ({reason}). "
                "Thử lại bằng lệnh `aiplus` hoặc `aiplus serve` ở cửa sổ khác."
            ) from exc

    # -- kích thước / trạng thái ------------------------------------------ #
    def _size(self) -> tuple[int, int]:
        try:
            size = self._app.output.get_size()
            return max(40, size.columns), max(10, size.rows)
        except Exception:  # noqa: BLE001
            term = shutil.get_terminal_size((100, 30))
            return max(40, term.columns), max(10, term.lines)

    def _width(self) -> int:
        return self._size()[0] - 2

    def _conversation_height(self) -> int:
        rows = self._size()[1]
        chrome = 6 + (10 if self.palette_open else 0)  # top + khung nhập + thanh dưới
        return max(5, rows - chrome)

    def _add(self, kind: str, content: str) -> None:
        with self._lock:
            self._blocks.append([kind, content])

    # -- phiên hội thoại: tab trên thanh đầu + lưu dữ liệu ----------------- #
    def _load_recent(self) -> None:
        try:
            self.recent = [s.name for s in self.store.list_all()[:6]]
        except Exception:  # noqa: BLE001 - lỗi đĩa không được làm chết giao diện
            self.recent = []

    def _save_session(self) -> None:
        if self.session is None:
            return
        try:
            self.session.cwd = str(self.cwd)
            self.session.model = self.model
            if not self.session.messages:
                return  # không lưu phiên rỗng
            with self._store_lock:
                self.store.save(self.session)
                self._load_recent()
        except Exception:  # noqa: BLE001
            pass

    def _maybe_title_session(self, text: str) -> None:
        """Tin nhắn đầu tiên của phiên rỗng -> đặt tên phiên theo nội dung (như OpenCode)."""
        if self.session is None or self.session.messages:
            return
        from aiplus.session import sanitize_name

        base = sanitize_name(" ".join(str(text).split())[:40]) or "phien"
        name, i = base, 2
        while self.store.exists(name) and name != self.session.name:
            name = f"{base}-{i}"
            i += 1
        old = self.session.name
        self.session.name = name
        try:
            if old != name and self.store.exists(old):
                self.store.delete(old)
        except Exception:  # noqa: BLE001
            pass

    def _new_session(self) -> None:
        from aiplus.session import new_session

        self._save_session()
        self.session = new_session(self.cfg, cwd=self.cwd)
        self.message_count = 0
        self._last_reply_text = ""
        with self._lock:
            self._blocks.clear()
        try:
            self._request("/session/clear", {})
        except ServiceError:
            pass
        self._load_recent()
        self._follow_tail = True

    def _open_session(self, name: str) -> None:
        sess = self.store.load(name)
        if sess is None:
            self._info(f"Không tìm thấy phiên: {name}")
            return
        if self.session is not None and self.session.name != sess.name:
            self._save_session()
        self.session = sess
        if sess.cwd and Path(sess.cwd).is_dir():
            self.cwd = Path(sess.cwd)
        if sess.model:
            self.model = sess.model
        msgs = [dict(m) for m in sess.messages]
        try:
            self._request("/session/load", {"messages": msgs})
        except ServiceError as exc:
            self._info(f"Không nạp được phiên vào service: {exc}")
        with self._lock:
            self._blocks.clear()
        for msg in msgs:
            role, content = str(msg.get("role") or ""), str(msg.get("content") or "")
            if role == "user":
                self._add("user", rich_to_ansi(self._user_text(content), width=self._width()))
            elif role == "assistant":
                self._add("assistant", markdown_to_ansi(content, width=self._width()))
        self.message_count = len(msgs)
        self._last_reply_text = next(
            (str(m.get("content")) for m in reversed(msgs) if m.get("role") == "assistant"), "")
        self._follow_tail = True
        self._load_recent()

    def _cycle_session(self) -> None:
        names = [s.name for s in self.store.list_all()]
        if not names:
            return
        current = self.session.name if self.session else None
        index = names.index(current) if current in names else -1
        self._open_session(names[(index + 1) % len(names)])

    # -- màn hình khởi đầu (logo giữa màn hình như OpenCode) -------------- #
    def _hero(self) -> str:
        from rich.text import Text

        width, _ = self._size()
        lines = logo_lines()
        block_width = max(len(line) for line in lines)
        left = max(0, (width - block_width) // 2)
        pad_top = max(0, (self._conversation_height() - 14) // 2)

        text = Text()
        text.append("\n" * pad_top)
        for i, line in enumerate(lines):
            style = "bold #fafafa" if i % 2 == 0 else "bold #a1a1aa"
            text.append(" " * left + line + "\n", style=style)
        text.append("\n" + " " * max(0, (width - 34) // 2), style="")
        text.append("AIPlus CLI", style="bold #a3e635")
        text.append(f" · v{__version__} · model {self.model}\n", style="#a1a1aa")
        text.append(" " * max(0, (width - 46) // 2), style="")
        text.append("Hỏi bất cứ điều gì… gõ /help để xem lệnh\n", style="#e4e4e7")
        text.append(" " * max(0, (width - 58) // 2), style="")
        text.append("Ví dụ: Viết hàm debounce bằng TypeScript\n", style="#52525b")
        return rich_to_ansi(text, width=width)

    def _render_conversation(self) -> str:
        with self._lock:
            blocks = [list(b) for b in self._blocks]
        if not blocks:
            content = self._hero()
        else:
            out = "\n".join(str(b[1]).rstrip("\n") for b in blocks)
            content = trim_lines(out + "\n")
        # Tự bám đuôi như terminal thật; PageUp để dừng bám và xem lại.
        if self._conversation_pane is not None:
            total = content.count("\n") + 1
            max_scroll = max(0, total - self._conversation_height())
            if self._follow_tail:
                self._conversation_pane.vertical_scroll = max_scroll
            else:
                self._conversation_pane.vertical_scroll = min(
                    self._conversation_pane.vertical_scroll, max_scroll)
        return content

    # -- thanh trên / dưới / trạng thái ô nhập ---------------------------- #
    def _top_bar_text(self) -> Any:
        from prompt_toolkit.formatted_text import FormattedText

        active = self.session.name if self.session else ""
        parts: list[tuple[str, str]] = [("class:topbar_title", " OC ")]
        for name in self.recent[:4]:
            label = name if len(name) <= 18 else name[:17] + "…"
            style = "class:topbar_title" if name == active else "class:topbar"
            parts.append((style, f" {label} "))
            parts.append(("class:topbar", "│"))
        parts.append(("class:topbar_title", " + "))
        parts.append(("class:topbar",
                      " ctrl+x n mới · ctrl+x l chuyển · ctrl+x m model · ctrl+x a fast/thinking "))
        return FormattedText(parts)

    def _input_status_text(self) -> Any:
        from prompt_toolkit.formatted_text import FormattedText

        width = self._width()
        model_part = f"· {self.ai_mode.title()} · {self.model} AIPlus API"
        right = "ctrl+p lệnh  ctrl+y copy  esc huỷ "
        gap = " " * max(1, width - len(f" {self.mode.title()} ") - len(model_part) - len(right))
        return FormattedText([
            ("class:status_mode", f" {self.mode.title()} "),
            ("class:status", f"{model_part}{gap}{right}"),
        ])

    def _bottom_bar_text(self) -> Any:
        from prompt_toolkit.formatted_text import FormattedText

        width = self._width()
        left = f" ◉ {self.cfg.get('space') or 'lamgamepro1/CodeGo'} · service {self.host}:{self.port}"
        if self._pending_files:
            left += f" · 📎 {len(self._pending_files)} tệp"
        right = f"v{__version__} "
        gap = " " * max(1, width - len(left) - len(right))
        return FormattedText([("class:bottombar", left + gap + right)])

    # -- bảng lệnh Ctrl+P ------------------------------------------------- #
    def _palette_matches(self) -> list[str]:
        query = (self._palette_buffer.text if self._palette_buffer is not None else "").strip().lower()
        items = list(SLASH_HELP)
        if query:
            items = [item for item in items if query in item.lower()]
        return items

    def _palette_text(self) -> Any:
        from prompt_toolkit.formatted_text import FormattedText

        if not self.palette_open:
            return FormattedText([])
        matches = self._palette_matches()
        if matches:
            self.palette_index = max(0, min(self.palette_index, len(matches) - 1))
        else:
            self.palette_index = 0
        parts: list[tuple[str, str]] = [("class:palette.title", " Tìm lệnh "), ("class:palette", " (Esc để đóng)\n\n")]
        for i, name in enumerate(matches[:7]):
            selected = i == self.palette_index
            style = "class:palette.selected" if selected else "class:palette"
            marker = "❯ " if selected else "  "
            desc = SLASH_HELP.get(name, "")
            parts.append((style, f"{marker}{name:<24}"))
            parts.append(("class:palette.key" if selected else "class:palette", f" {desc}\n"))
        if not matches:
            parts.append(("class:palette", "  Không có lệnh khớp.\n"))
        return FormattedText(parts)

    def _toggle_palette(self, open_: bool | None = None) -> None:
        self.palette_open = not self.palette_open if open_ is None else open_
        self.palette_index = 0
        if self._palette_buffer is not None:
            self._palette_buffer.reset()
        if self._app is not None:
            target = self._palette_query_window if self.palette_open else self._input_window
            if target is not None:
                self._app.layout.focus(target)
        self._invalidate()

    def _execute_palette(self) -> None:
        matches = self._palette_matches()
        if not matches:
            self._toggle_palette(False)
            return
        command = matches[self.palette_index]
        self._toggle_palette(False)
        if command in NO_ARG_COMMANDS:
            self._handle_slash(command)
        else:
            self._input_buffer.text = command + " "
            self._input_buffer.cursor_position = len(self._input_buffer.text)
        self._invalidate()

    # -- vòng đời ứng dụng ------------------------------------------------ #
    def _make_style(self) -> Any:
        from prompt_toolkit.styles import Style

        return Style.from_dict(dict(PALETTE[self.theme]))

    def _build_app(self, input: Any = None, output: Any = None) -> Any:
        from prompt_toolkit import Application
        from prompt_toolkit.buffer import Buffer
        from prompt_toolkit.completion import WordCompleter
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import HSplit, Layout, ScrollablePane, VSplit, Window
        from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
        from prompt_toolkit.widgets import Frame

        from aiplus.util import home

        self._input_buffer = Buffer(
            name="input",
            multiline=True,
            completer=WordCompleter(sorted(cmd.split(" ")[0] for cmd in SLASH_HELP),
                                    ignore_case=True, sentence=False),
            complete_while_typing=True,
            history=FileHistory(str(home() / "history_tui")),
        )
        self._palette_buffer = Buffer(name="palette", multiline=False)

        conversation_window = Window(
            content=FormattedTextControl(lambda: ANSI(self._render_conversation())),
            wrap_lines=True,
            style="class:conversation",
        )
        self._conversation_pane = ScrollablePane(
            conversation_window, keep_cursor_visible=False, show_scrollbar=False,
        )
        palette_window = Window(
            content=FormattedTextControl(self._palette_text),
            height=lambda: 10 if self.palette_open else 0,
            style="class:palette",
        )
        self._palette_window = palette_window
        palette_query = Window(
            content=BufferControl(buffer=self._palette_buffer),
            height=lambda: 1 if self.palette_open else 0,
            style="class:palette",
        )
        self._palette_query_window = palette_query
        self._input_window = Window(
            content=BufferControl(buffer=self._input_buffer),
            height=lambda: min(6, max(1, self._input_buffer.document.line_count)),
            style="class:input",
        )
        input_frame = Frame(HSplit([
            VSplit([
                Window(content=FormattedTextControl(lambda: [("class:prompt", " ❯ ")]),
                       width=3, style="class:input"),
                self._input_window,
            ]),
            Window(content=FormattedTextControl(self._input_status_text),
                   height=1, style="class:status"),
        ]))

        layout = Layout(HSplit([
            Window(content=FormattedTextControl(self._top_bar_text),
                   height=1, style="class:topbar"),
            self._conversation_pane,
            palette_window,
            palette_query,
            input_frame,
            Window(content=FormattedTextControl(self._bottom_bar_text),
                   height=1, style="class:bottombar"),
        ]), focused_element=self._input_window)

        kb = KeyBindings()
        palette_open = Condition(lambda: self.palette_open)
        palette_closed = ~palette_open

        @kb.add("enter", filter=palette_closed)
        def _(event: Any) -> None:
            if self._input_buffer.text.strip():
                self._submit()

        @kb.add("escape", "enter", filter=palette_closed)
        def _(event: Any) -> None:
            self._input_buffer.insert_text("\n")

        @kb.add("c-p")
        def _(event: Any) -> None:
            self._toggle_palette()

        @kb.add("enter", filter=palette_open)
        def _(event: Any) -> None:
            self._execute_palette()

        @kb.add("up", filter=palette_open)
        def _(event: Any) -> None:
            self.palette_index = max(0, self.palette_index - 1)
            event.app.invalidate()

        @kb.add("down", filter=palette_open)
        def _(event: Any) -> None:
            self.palette_index += 1
            event.app.invalidate()

        @kb.add("escape", filter=palette_open)
        def _(event: Any) -> None:
            self._toggle_palette(False)

        @kb.add("c-c")
        def _(event: Any) -> None:
            if self._input_buffer.text:
                self._input_buffer.reset()
            elif self.busy:
                self._cancel_requested = True
            else:
                event.app.exit()

        @kb.add("c-d")
        def _(event: Any) -> None:
            event.app.exit()

        @kb.add("c-l")
        def _(event: Any) -> None:
            with self._lock:
                self._blocks.clear()
            self._follow_tail = True
            event.app.invalidate()

        @kb.add("c-y")
        def _(event: Any) -> None:
            self._copy_last_reply()

        @kb.add("c-x", "n")
        def _(event: Any) -> None:
            self._new_session()
            event.app.invalidate()

        @kb.add("c-x", "l")
        def _(event: Any) -> None:
            self._cycle_session()
            event.app.invalidate()

        @kb.add("c-x", "m")
        def _(event: Any) -> None:
            self._input_buffer.text = "/model "
            self._input_buffer.cursor_position = len(self._input_buffer.text)
            event.app.layout.focus(self._input_window)

        @kb.add("c-x", "a")
        def _(event: Any) -> None:
            self._set_ai_mode("thinking" if self.ai_mode == "fast" else "fast")
            event.app.invalidate()

        @kb.add("escape", filter=palette_closed)
        def _(event: Any) -> None:
            if self.busy:
                self._cancel_requested = True
                event.app.invalidate()

        @kb.add("pageup")
        def _(event: Any) -> None:
            self._scroll_conversation(-10)

        @kb.add("pagedown")
        def _(event: Any) -> None:
            self._scroll_conversation(10)

        app = Application(
            layout=layout,
            key_bindings=kb,
            full_screen=True,
            mouse_support=True,
            style=self._make_style(),
            input=input,
            output=output,
        )
        self._app = app
        return app

    def _scroll_conversation(self, delta: int) -> None:
        if self._conversation_pane is None:
            return
        self._follow_tail = False
        height = self._conversation_height()
        with self._lock:
            total = sum(str(b[1]).count("\n") + 1 for b in self._blocks)
        max_scroll = max(0, total - height)
        new_scroll = max(0, min(max_scroll, self._conversation_pane.vertical_scroll + delta))
        self._conversation_pane.vertical_scroll = new_scroll
        if new_scroll >= max_scroll:
            self._follow_tail = True
        self._invalidate()

    # -- gửi / nhận ------------------------------------------------------- #
    def _submit(self) -> None:
        text = self._input_buffer.text.strip()
        self._input_buffer.reset()
        if not text:
            return
        if self._resolve_pending_confirm(text):
            self._invalidate()
            return
        self._add("user", rich_to_ansi(self._user_text(text), width=self._width()))
        if text.startswith("!"):
            self._run_shell(text[1:])
        elif text.startswith("/"):
            self._handle_slash(text)
        else:
            self._maybe_title_session(text)
            if self.session is not None:
                self.session.add("user", text, cwd=str(self.cwd))
                self._save_session()
            self._start_request(text)
        self._follow_tail = True
        self._invalidate()

    @staticmethod
    def _user_text(text: str) -> Any:
        from rich.text import Text

        t = Text()
        t.append("❯ ", style="bold #a3e635")
        t.append(text, style="bold")
        return t

    def _invalidate(self) -> None:
        try:
            if self._app is not None:
                self._app.invalidate()
        except Exception:  # noqa: BLE001
            pass

    def _start_request(self, text: str) -> None:
        if self.busy:
            self._add("info", ui.dim("Đang chờ câu trả lời trước, hãy đợi hoặc bấm Esc để huỷ."))
            return
        self.busy = True
        self._busy_since = time.time()
        self._cancel_requested = False
        with self._lock:
            self._blocks.append(["thinking", ""])
            self._thinking_index = len(self._blocks) - 1
        threading.Thread(target=self._spinner_loop, daemon=True).start()
        threading.Thread(target=self._request_worker, args=(text,), daemon=True).start()

    def _spinner_loop(self) -> None:
        """Cập nhật spinner theo thời gian thực - không phụ thuộc vào phím bấm."""
        while self.busy:
            elapsed = time.time() - self._busy_since
            frame = SPINNER[self.spin % len(SPINNER)]
            self.spin += 1
            with self._lock:
                if self._thinking_index is not None and self._thinking_index < len(self._blocks):
                    if self._blocks[self._thinking_index][0] == "thinking":
                        self._blocks[self._thinking_index][1] = (
                            f" {frame} AIPlus đang suy nghĩ… {elapsed:.0f}s (Esc để huỷ)")
            self._invalidate()
            time.sleep(0.1)

    def _set_thinking(self, content: str) -> None:
        with self._lock:
            if self._thinking_index is not None and self._thinking_index < len(self._blocks):
                self._blocks[self._thinking_index] = ["assistant", content]

    def _request_worker(self, text: str) -> None:
        timeout = max(60.0, float(self.cfg.get("request_timeout") or 180) * 2)
        reply = ""
        error = ""
        try:
            payload: dict[str, Any] = {"message": text}
            if self._pending_files:
                payload["files"] = [str(p) for p in self._pending_files]
                self._pending_files = []
            data = self._request("/chat", payload, timeout=timeout)
            reply = str(data.get("reply") or "")
        except ServiceError as exc:
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - không để thread chết im lặng
            error = f"Lỗi không xác định: {type(exc).__name__}: {exc}"
        if error:
            self.busy = False
            self._set_thinking(rich_to_ansi(self._styled(f"⚠ {error}", "bold #ef4444"),
                                           width=self._width()))
            self._invalidate()
            return
        if not reply.strip():
            self.busy = False
            self._set_thinking(ui.dim("Space trả về câu trả lời rỗng, thử lại nhé."))
            self._invalidate()
            return
        self.message_count += 2
        self._last_reply_text = reply
        if self.session is not None:
            self.session.add("assistant", reply, cwd=str(self.cwd))
            self._save_session()
        self._stream_reply(reply)
        self.busy = False
        self._follow_tail = True
        self._invalidate()

    def _stream_reply(self, reply: str) -> None:
        chunks = split_chunks(reply)
        per_step = max(1, len(chunks) // 240)
        partial = ""
        for i in range(0, len(chunks), per_step):
            if self._cancel_requested:
                partial += "\n… (đã dừng hiển thị theo yêu cầu)"
                break
            partial += "".join(chunks[i:i + per_step])
            self._set_thinking(partial + "▌")
            self._invalidate()
            time.sleep(0.012)
        rendered = markdown_to_ansi(reply, width=self._width())
        if self._cancel_requested:
            rendered += ui.dim("\n(đã dừng hiển thị theo yêu cầu)")
        self._set_thinking(rendered)

    @staticmethod
    def _styled(text: str, style: str) -> Any:
        from rich.text import Text

        return Text(text, style=style)

    def _copy_last_reply(self) -> None:
        if not self._last_reply_text:
            self._add("info", ui.dim("Chưa có câu trả lời nào để copy."))
        elif copy_to_clipboard(self._last_reply_text):
            self._add("info", ui.ok("Đã copy câu trả lời gần nhất vào clipboard."))
        else:
            self._add("info", ui.warn("Không copy được vào clipboard trên máy này."))
        self._invalidate()

    # -- xác nhận y/n cho hành động nguy hiểm (ghi tệp, chạy lệnh của agent) -- #
    _YES = {"y", "yes", "có", "co", "đồng ý", "dong y", "ok"}
    _NO = {"n", "no", "không", "khong", "huỷ", "huy", "cancel"}

    def _resolve_pending_confirm(self, text: str) -> bool:
        """Đang chờ xác nhận: 'y'/'n' trả lời và mở khoá luồng đang chờ. Trả True nếu đã xử lý."""
        slot = self._pending_confirm
        if slot is None:
            return False
        low = text.strip().lower()
        if low in self._YES:
            slot["answer"] = True
            slot["event"].set()
            self._pending_confirm = None
            self._add("info", ui.dim("→ Đồng ý."))
            return True
        if low in self._NO:
            slot["answer"] = False
            slot["event"].set()
            self._pending_confirm = None
            self._add("info", ui.dim("→ Huỷ."))
            return True
        self._info("Đang chờ xác nhận: gõ y (đồng ý) hoặc n (huỷ).")
        return True

    def _ask_confirm(self, question: str, timeout: float = 900) -> bool:
        """Hỏi y/n qua dòng nhập chính (dùng cho agent chạy ở luồng nền)."""
        event = threading.Event()
        slot: dict[str, Any] = {"question": question, "event": event, "answer": False}
        self._pending_confirm = slot
        self._add("info", rich_to_ansi(self._styled(f"❓ {question}  [y/n]", "bold #f59e0b"),
                                      width=self._width()))
        self._invalidate()
        event.wait(timeout)
        self._pending_confirm = None
        return bool(slot["answer"])

    # -- chạy lệnh / agent / áp dụng code trên máy ------------------------- #
    def _run_shell(self, cmd: str) -> None:
        cmd = str(cmd or "").strip()
        if not cmd:
            self._info("Cách dùng: /run <lệnh> (hoặc !lệnh)")
            return
        self._add("shell", rich_to_ansi(self._styled(f"$ {cmd}", "#a3e635"), width=self._width()))

        def work() -> None:
            from aiplus import tools

            try:
                code, out = tools.run_shell(cmd, cwd=self.cwd, timeout=120)
            except Exception as exc:  # noqa: BLE001 - lỗi lệnh không được làm chết giao diện
                self._add("info", ui.err(f"Lỗi chạy lệnh: {exc}"))
                self._invalidate()
                return
            text = str(out).rstrip()
            if code != 0:
                text += f"\n(mã thoát {code})"
            self._add("shell", rich_to_ansi(self._styled(text or "(không có đầu ra)", "#a1a1aa"),
                                            width=self._width()))
            self._follow_tail = True
            self._invalidate()

        threading.Thread(target=work, daemon=True).start()

    def _start_agent(self, goal: str) -> None:
        goal = str(goal or "").strip()
        if not goal:
            self._info("Cách dùng: /agent <mục tiêu>, ví dụ: /agent thêm trang đăng nhập vào dự án")
            return
        if self.busy:
            self._info("Đang bận một lượt khác, đợi xong hoặc Esc để huỷ.")
            return
        self.busy = True
        self._busy_since = time.time()
        self._cancel_requested = False
        with self._lock:
            self._blocks.append(["thinking", ""])
            self._thinking_index = len(self._blocks) - 1
        threading.Thread(target=self._spinner_loop, daemon=True).start()
        threading.Thread(target=self._agent_worker, args=(goal,), daemon=True).start()

    def _agent_worker(self, goal: str) -> None:
        from aiplus.agent import AgentRunner
        from aiplus.backend import AIPlusBackend

        def output(line: str) -> None:
            self._add("tool", ui.dim(str(line)))
            self._follow_tail = True
            self._invalidate()

        try:
            runner = AgentRunner(
                AIPlusBackend(cfg=self.cfg), self.cfg, cwd=self.cwd,
                confirm_fn=self._ask_confirm, output_fn=output,
            )
            steps = int(self.cfg.get("agent_steps") or 8)
            result = runner.run(goal, max_steps=steps, yes=False)
            summary = str(result.get("summary") or "")
            body = (f"**Agent xong** ({result.get('steps', 0)} bước): {summary}" if result.get("success")
                    else f"**Agent dừng**: {summary}")
            self._set_thinking(markdown_to_ansi(body, width=self._width()))
        except Exception as exc:  # noqa: BLE001
            self._set_thinking(ui.err(f"Agent lỗi: {exc}"))
        finally:
            self.busy = False
            self._follow_tail = True
            self._invalidate()

    def _apply_last_reply(self) -> None:
        from aiplus import patch as patch_mod

        blocks = [b for b in patch_mod.extract_code_blocks(self._last_reply_text) if b.path]
        if not blocks:
            self._info("Câu trả lời gần nhất không có khối mã kèm đường dẫn tệp (dạng ```python path=...).")
            return

        def work() -> None:
            previews = patch_mod.preview_blocks(blocks, self.cwd)
            valid = []
            for preview in previews:
                if preview.get("error"):
                    self._add("info", ui.warn(f"{preview.get('path')}: {preview['error']}"))
                    continue
                valid.append(preview)
                self._add("diff", rich_to_ansi(
                    self._styled(str(preview.get("diff") or ""), "#a1a1aa"), width=self._width()))
            self._invalidate()
            if not valid:
                return
            if self._ask_confirm(f"Ghi {len(valid)} tệp vào {self.cwd}?"):
                results = patch_mod.apply_blocks(blocks, self.cwd, auto=True)
                written = [str(r.get("path")) for r in results if r.get("status") == "written"]
                self._info("Đã ghi: " + (", ".join(written) or "(không có tệp nào)"))
            else:
                self._info("Đã huỷ ghi tệp.")
            self._invalidate()

        threading.Thread(target=work, daemon=True).start()

    def _undo_last_write(self) -> None:
        def work() -> None:
            from aiplus import patch as patch_mod

            backups = patch_mod.list_backups()
            if not backups:
                self._info("Chưa có lần ghi tệp nào để hoàn tác.")
                return
            latest = backups[0]
            names = ", ".join(str(f.get("path")) for f in latest["files"])
            if self._ask_confirm(f"Khôi phục lần ghi {latest['stamp']} ({names})?"):
                restored = patch_mod.restore_last(self.cwd)
                self._info("Đã khôi phục: " + ", ".join(restored) if restored
                           else "Không khôi phục được tệp nào.")
            else:
                self._info("Đã huỷ.")
            self._invalidate()

        threading.Thread(target=work, daemon=True).start()

    def _set_ai_mode(self, mode: str) -> None:
        mode = str(mode or "").strip().lower()
        if mode not in {"fast", "thinking"}:
            self._info("Chỉ nhận: fast hoặc thinking")
            return
        try:
            self._request("/config", {"ai_mode": mode})
        except ServiceError as exc:
            self._info(f"Service báo lỗi: {exc}")
            return
        self.ai_mode = mode
        self.cfg["ai_mode"] = mode
        try:
            from aiplus import config as config_mod

            config_mod.set_value("ai_mode", mode)
        except Exception:  # noqa: BLE001 - không lưu được cấu hình thì vẫn dùng trong phiên
            pass
        self._info(f"Chế độ AI: {mode.title()} "
                   + ("(prompt suy luận đầy đủ)" if mode == "thinking" else "(trả lời nhanh)"))

    # -- lệnh slash ------------------------------------------------------- #
    def _info(self, text: str) -> None:
        self._add("info", ui.dim(text))

    def _handle_slash(self, raw: str) -> None:
        parts = raw[1:].split(maxsplit=1)
        cmd = (parts[0] if parts else "").lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in {"exit", "quit"}:
            self._app.exit()
            return
        if cmd == "help":
            from rich.table import Table

            table = Table(title="Lệnh giao diện AIPlus", border_style="#27272a", show_lines=False)
            table.add_column("Lệnh", style="bold #a3e635", no_wrap=True)
            table.add_column("Mô tả")
            for name, desc in SLASH_HELP.items():
                table.add_row(name, desc)
            self._add("info", rich_to_ansi(table, width=self._width()))
            return
        if cmd == "clear":
            with self._lock:
                self._blocks.clear()
            self._follow_tail = True
            return
        if cmd == "theme":
            self.theme = "light" if self.theme == "dark" else "dark"
            if self._app is not None:
                self._app.style = self._make_style()
            self._info(f"Đã đổi giao diện: {self.theme}")
            return
        if cmd == "pwd":
            self._info(str(self.cwd))
            return
        if cmd == "cd":
            target = Path(arg or "~").expanduser()
            target = target if target.is_absolute() else (self.cwd / target)
            if target.is_dir():
                self.cwd = target.resolve()
                try:
                    self._request("/config", {"cwd": str(self.cwd)})
                except ServiceError as exc:
                    self._info(f"Thư mục đổi tại giao diện nhưng service báo: {exc}")
                else:
                    self._info(f"Đã chuyển tới: {self.cwd}")
            else:
                self._info(f"Thư mục không tồn tại: {target}")
            return
        if cmd == "ls":
            from aiplus import tools

            try:
                self._add("info", tools.list_dir(arg or ".", cwd=self.cwd))
            except Exception as exc:  # noqa: BLE001
                self._info(f"Lỗi: {exc}")
            return
        if cmd in {"open", "cat"}:
            if not arg:
                self._info("Cách dùng: /open <tệp>")
                return
            from aiplus import tools

            try:
                self._add("info", tools.read_file(arg, cwd=self.cwd))
            except Exception as exc:  # noqa: BLE001
                self._info(f"Lỗi: {exc}")
            return
        if cmd == "attach":
            if not arg:
                self._info("Cách dùng: /attach <đường dẫn ảnh hoặc tệp>")
                return
            target = Path(arg).expanduser()
            target = target if target.is_absolute() else (self.cwd / target)
            if target.is_file():
                self._pending_files.append(target)
                self._info(f"Đã đính kèm ({len(self._pending_files)}): {target.name}")
            else:
                self._info(f"Không thấy tệp: {target}")
            return
        if cmd == "detach":
            self._pending_files.clear()
            self._info("Đã bỏ hết tệp đính kèm.")
            return
        if cmd == "copy":
            self._copy_last_reply()
            return
        if cmd == "mode":
            if arg not in {"build", "plan", "ask"}:
                self._info(f"Chế độ hiện tại: {self.mode}. Đổi bằng: /mode build|plan|ask")
                return
            try:
                self._request("/config", {"mode": arg})
            except ServiceError as exc:
                self._info(f"Service báo lỗi: {exc}")
                return
            self.mode = arg
            self._info(f"Đã đổi chế độ: {arg}")
            return
        if cmd in {"fast", "thinking"}:
            self._set_ai_mode(cmd)
            return
        if cmd == "aimode":
            if arg in {"fast", "thinking"}:
                self._set_ai_mode(arg)
            elif arg:
                self._info("Chỉ nhận: /aimode fast hoặc /aimode thinking")
            else:
                self._info(f"Chế độ AI hiện tại: {self.ai_mode}. Chuyển: /aimode fast|thinking "
                           "(hoặc ctrl+x a)")
            return
        if cmd == "run":
            self._run_shell(arg)
            return
        if cmd == "agent":
            self._start_agent(arg)
            return
        if cmd == "apply":
            self._apply_last_reply()
            return
        if cmd == "undo":
            self._undo_last_write()
            return
        if cmd == "grep":
            if not arg:
                self._info("Cách dùng: /grep <mẫu regex>")
                return
            from aiplus import tools

            try:
                self._add("info", tools.grep(arg, cwd=self.cwd))
            except Exception as exc:  # noqa: BLE001
                self._info(f"Lỗi: {exc}")
            return
        if cmd == "model":
            if not arg:
                self._info(f"Model hiện tại: {self.model}. Đổi bằng: /model <tên> (xem /models)")
                return
            try:
                self._request("/config", {"model": arg})
            except ServiceError as exc:
                self._info(f"Service báo lỗi: {exc}")
                return
            self.model = arg
            self._info(f"Đã đổi model: {arg}")
            return
        if cmd == "models":
            self._info("Đang hỏi Space danh sách model…")
            self._invalidate()
            try:
                data = self._request("/models", timeout=90)
            except ServiceError as exc:
                self._info(f"Lỗi: {exc}")
                return
            models = data.get("models") or []
            if models:
                self._info("Model trên Space: " + ", ".join(str(m) for m in models))
            else:
                self._info("Space trả danh sách rỗng (dùng tạm model mặc định: " + self.model + ").")
            return
        if cmd in {"stats", "service"}:
            try:
                snap = self._request("/session")
            except ServiceError as exc:
                self._info(f"Lỗi: {exc}")
                return
            lines = [f"{k}: {snap.get(k)}" for k in
                     ("service", "version", "space", "model", "mode", "cwd", "messages",
                      "started_at", "pid", "last_error") if snap.get(k) not in {None, ""}]
            self._add("info", rich_to_ansi(self._styled("\n".join(lines), "#a1a1aa"),
                                          width=self._width()))
            return
        if cmd == "new":
            self._new_session()
            return
        if cmd == "save":
            self._save_session()
            self._info(f"Đã lưu phiên: {self.session.name if self.session else '(chưa có)'}")
            return
        if cmd == "switch":
            if arg:
                self._open_session(arg)
            else:
                self._load_recent()
                self._info("Các phiên đã lưu: " + (", ".join(self.recent) or "(chưa có)")
                           + " · dùng /switch <tên>")
            return
        if cmd == "rename":
            if not arg or self.session is None:
                self._info("Cách dùng: /rename <tên mới>")
                return
            from aiplus.session import sanitize_name

            old = self.session.name
            new_name = sanitize_name(arg)
            self.session.name = new_name
            try:
                if old != new_name and self.store.exists(old):
                    self.store.delete(old)
            except Exception:  # noqa: BLE001
                pass
            self._save_session()
            self._info(f"Đã đổi tên: {old} → {new_name}")
            return
        if cmd == "delete":
            if not arg:
                self._info("Cách dùng: /delete <tên phiên> (xem tên bằng /sessions)")
                return
            if self.store.delete(arg):
                if self.session is not None and self.session.name == arg:
                    self.session = None
                    self._new_session()
                else:
                    self._load_recent()
                self._info(f"Đã xoá phiên: {arg}")
            else:
                self._info(f"Không thấy phiên: {arg}")
            return
        if cmd == "export":
            path = Path(arg or f"aiplus-{time.strftime('%Y%m%d-%H%M%S')}.md").expanduser()
            path = path if path.is_absolute() else (self.cwd / path)
            with self._lock:
                blocks = [list(b) for b in self._blocks]
            plain = []
            for kind, content in blocks:
                clean = re.sub(r"\x1b\[[0-9;]*m", "", str(content))
                plain.append(f"## Người dùng\n{clean}" if kind == "user" else f"### {kind}\n{clean}")
            path.write_text("\n\n".join(plain) + "\n", encoding="utf-8")
            self._info(f"Đã xuất hội thoại → {path}")
            return
        if cmd == "sessions":
            self._load_recent()
            if not self.recent:
                self._info("Chưa có phiên nào được lưu.")
            else:
                self._info("Phiên đã lưu: " + ", ".join(self.recent))
            return
        if cmd == "doctor":
            from aiplus.cli import run_doctor

            try:
                lines, ok = run_doctor(self.cfg, offline=True)
            except Exception as exc:  # noqa: BLE001
                self._info(f"Lỗi chẩn đoán: {exc}")
                return
            self._add("info", "\n".join(lines) + ("\n(môi trường OK)" if ok else "\n(có cảnh báo)"))
            return
        if cmd == "version":
            self._info(f"AIPlus CLI {__version__} · Python {os.sys.version.split()[0]}")
            return
        self._info(f"Lệnh không rõ: /{cmd}. Gõ /help để xem danh sách.")

    # -- chạy ------------------------------------------------------------- #
    def run(self) -> int:
        # Mở lại cuộc hội thoại gần nhất (dữ liệu lưu ở ~/.aiplus/sessions), chưa có thì tạo mới.
        self._load_recent()
        saved = self.store.list_all()
        if saved:
            self._open_session(saved[0].name)
        else:
            self._new_session()
        app = self._build_app()
        try:
            app.run()
        finally:
            self._save_session()
        print(ui.dim(f"Cảm ơn đã dùng AIPlus CLI. Service nền vẫn chạy ở {self.host}:{self.port} "
                     "(tắt bằng: aiplus serve --stop)."))
        return 0


def run_tui(cfg: dict[str, Any], host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
            cwd: Path | None = None, service: dict[str, Any] | None = None) -> int:
    """Điểm vào cho `aiplus` và `aiplus tui`."""
    from aiplus.server import ensure_service

    if service is None:
        service = ensure_service(cfg, host=host, port=port)
    if not service.get("ok", True) and service.get("error"):
        print(ui.err(str(service["error"])))
        return 1
    gui = AIPlusTUI(cfg, host=host, port=port, service=service, cwd=cwd)
    # Đồng bộ cờ dòng lệnh (--model, --temp...) và thư mục làm việc sang service,
    # vì service nền tự đọc cấu hình từ đĩa chứ không thấy tham số của tiến trình này.
    overrides = {key: cfg.get(key) for key in
                 ("model", "temperature", "top_p", "repetition_penalty", "show_stats", "ai_mode")}
    overrides["cwd"] = str(gui.cwd)
    overrides["mode"] = gui.mode
    try:
        gui._request("/config", overrides)
    except ServiceError:
        pass
    return gui.run()


__all__ = ["AIPlusTUI", "run_tui", "rich_to_ansi", "markdown_to_ansi", "split_chunks", "trim_lines",
           "logo_lines", "copy_to_clipboard", "ServiceError", "SLASH_HELP"]
