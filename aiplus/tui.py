"""Giao diện fullscreen kiểu OpenCode TUI (prompt_toolkit + rich) cho AIPlus CLI.

Luồng khởi chạy của `aiplus` (khi chạy trong terminal thật):

    1. Khởi động background service (aiplus.server) ở 127.0.0.1:4096 nếu chưa có.
    2. Mở giao diện fullscreen: khung hội thoại cuộn được, thanh trạng thái,
       ô nhập lệnh có gợi ý lệnh "/" và lịch sử bấm mũi tên.
    3. Mọi lượt chat gửi qua service (1 kết nối AI duy nhất), câu trả lời hiện
       dần từng đoạn rồi được render Markdown có màu cú pháp.

Không có terminal thật (pipe/file) hoặc thiếu prompt_toolkit -> dùng lại chat
dòng lệnh cũ (`aiplus chat --plain`).
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from aiplus import __version__, ui

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4096
MAX_CONVO_LINES = 600
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

SLASH_HELP: dict[str, str] = {
    "/help": "Xem tất cả lệnh của giao diện",
    "/exit (/quit)": "Thoát giao diện (service nền vẫn chạy)",
    "/clear": "Xoá màn hình hội thoại",
    "/new": "Bắt đầu hội thoại mới (xoá lịch sử ở service)",
    "/model [tên]": "Xem/đổi model đang dùng",
    "/models": "Liệt kê model lấy từ Space (/list_models)",
    "/mode [build|plan|ask]": "Chế độ AI: build=sửa được, plan=chỉ lập kế hoạch, ask=hỏi đáp thuần",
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

PALETTE: dict[str, dict[str, str]] = {
    "dark": {
        "app": "bg:#09090b #fafafa",
        "conversation": "bg:#09090b #e4e4e7",
        "status": "bg:#18181b #a1a1aa",
        "status_mode": "bg:#18181b #a3e635 bold",
        "input": "bg:#111113 #fafafa",
        "prompt": "#a3e635 bold",
        "hint": "bg:#111113 #71717a",
        "frame": "#27272a",
    },
    "light": {
        "app": "bg:#fafafa #18181b",
        "conversation": "bg:#fafafa #27272a",
        "status": "bg:#e4e4e7 #52525b",
        "status_mode": "bg:#e4e4e7 #15803d bold",
        "input": "bg:#ffffff #18181b",
        "prompt": "#15803d bold",
        "hint": "bg:#ffffff #a1a1aa",
        "frame": "#d4d4d8",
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
        self.model = str(self.cfg.get("model") or "CDG-1.5")
        self.busy = False
        self.spin = 0
        self.message_count = 0
        self._cancel_requested = False
        self._blocks: list[tuple[str, str]] = []  # (loại, nội dung ANSI)
        self._app: Any = None
        self._input_buffer: Any = None
        self._lock = threading.Lock()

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

    # -- dựng khung hội thoại -------------------------------------------- #
    def _width(self) -> int:
        try:
            return max(40, self._app.output.get_size().columns - 2)
        except Exception:  # noqa: BLE001
            return max(40, shutil.get_terminal_size((100, 30)).columns - 2)

    def _add(self, kind: str, content: str) -> None:
        with self._lock:
            self._blocks.append((kind, content))

    def _render_conversation(self) -> str:
        with self._lock:
            blocks = list(self._blocks)
        out = "\n".join(content.rstrip("\n") for _kind, content in blocks)
        return trim_lines(out + "\n")

    def _banner(self) -> str:
        from rich.panel import Panel
        from rich.text import Text

        body = Text()
        body.append("AIPlus CLI", style="bold #a3e635")
        body.append(f"  v{__version__}\n", style="dim")
        body.append("model: ", style="dim")
        body.append(f"{self.model}", style="bold")
        body.append("   ·   ", style="dim")
        body.append(str(self.cwd), style="")
        body.append("\n")
        body.append(f"service: {self.host}:{self.port}", style="dim")
        if self.service_info.get("pid"):
            body.append(f" (pid {self.service_info['pid']})", style="dim")
        body.append("\nGõ ", style="dim")
        body.append("/help", style="bold")
        body.append(" để xem lệnh · nhập yêu cầu lập trình bằng tiếng Việt · ", style="dim")
        body.append("Esc", style="bold")
        body.append(" huỷ · ", style="dim")
        body.append("Ctrl+L", style="bold")
        body.append(" xoá · ", style="dim")
        body.append("Ctrl+C", style="bold")
        body.append(" 2 lần để thoát", style="dim")
        return rich_to_ansi(Panel(body, border_style="#27272a", padding=(0, 1)), width=self._width())

    # -- thanh trạng thái ------------------------------------------------- #
    def _status_text(self) -> Any:
        from prompt_toolkit.formatted_text import FormattedText

        if self.busy:
            frame = SPINNER[self.spin % len(SPINNER)]
            self.spin += 1
            state = f" {frame} đang gửi tới Space…"
        else:
            state = ""
        clock = time.strftime("%H:%M:%S")
        parts: list[tuple[str, str]] = [
            ("class:status_mode", f" {self.mode} "),
            ("class:status", f" · {self.model} · {self.cwd} · service {self.host}:{self.port}"
                             f" · {self.message_count} tin · {clock}{state} "),
        ]
        return FormattedText(parts)

    def _input_hint(self) -> Any:
        from prompt_toolkit.formatted_text import FormattedText

        return FormattedText([
            ("class:hint", " Enter gửi · Alt+Enter xuống dòng · / lệnh · Tab gợi ý · Esc huỷ "),
        ])

    # -- vòng đời ứng dụng ------------------------------------------------ #
    def _build_app(self, input: Any = None, output: Any = None) -> Any:
        from prompt_toolkit import Application
        from prompt_toolkit.buffer import Buffer
        from prompt_toolkit.completion import WordCompleter
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import HSplit, Layout, ScrollablePane, Window
        from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
        from prompt_toolkit.styles import Style
        from aiplus.util import home

        self._input_buffer = Buffer(
            name="input",
            multiline=True,
            completer=WordCompleter(
                sorted(cmd.split(" ")[0] for cmd in SLASH_HELP), ignore_case=True,
                sentence=False, match_middle=False,
            ),
            complete_while_typing=True,
            history=FileHistory(str(home() / "history_tui")),
        )

        conversation = ScrollablePane(
            Window(
                content=FormattedTextControl(lambda: ANSI(self._render_conversation())),
                wrap_lines=True,
                style="class:conversation",
            ),
            show_scrollbar=True,
        )
        status = Window(
            content=FormattedTextControl(self._status_text),
            height=1,
            style="class:status",
        )
        hint = Window(
            content=FormattedTextControl(self._input_hint),
            height=1,
            style="class:hint",
        )
        input_window = Window(
            content=BufferControl(buffer=self._input_buffer),
            height=lambda: min(6, max(1, self._input_buffer.document.line_count)),
            style="class:input",
        )
        prompt = Window(
            content=FormattedTextControl(lambda: [("class:prompt", "aiplus> ")]),
            width=9,
            style="class:input",
        )
        from prompt_toolkit.layout import VSplit

        layout = Layout(
            HSplit([
                conversation,
                status,
                hint,
                VSplit([prompt, input_window]),
            ]),
            focused_element=input_window,
        )

        kb = KeyBindings()

        @kb.add("enter")
        def _(event: Any) -> None:
            if self._input_buffer.text.strip():
                self._submit()

        @kb.add("escape", "enter")
        def _(event: Any) -> None:
            self._input_buffer.insert_text("\n")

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
            event.app.invalidate()

        @kb.add("escape")
        def _(event: Any) -> None:
            if self.busy:
                self._cancel_requested = True
                event.app.invalidate()

        palette = PALETTE[self.theme]
        style = Style.from_dict({
            "app": palette["app"],
            "conversation": palette["conversation"],
            "status": palette["status"],
            "status_mode": palette["status_mode"],
            "input": palette["input"],
            "prompt": palette["prompt"],
            "hint": palette["hint"],
            "frame": palette["frame"],
        })

        app = Application(
            layout=layout,
            key_bindings=kb,
            full_screen=True,
            mouse_support=True,
            style=style,
            input=input,
            output=output,
        )
        self._app = app
        return app

    # -- gửi / nhận ------------------------------------------------------- #
    def _submit(self) -> None:
        text = self._input_buffer.text.strip()
        self._input_buffer.reset()
        if not text:
            return
        self._add("user", rich_to_ansi(self._user_text(text), width=self._width()))
        if text.startswith("/"):
            self._handle_slash(text)
        else:
            self._start_request(text)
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
            self._app.invalidate()
        except Exception:  # noqa: BLE001
            pass

    def _start_request(self, text: str) -> None:
        if self.busy:
            self._add("info", ui.dim("Đang chờ câu trả lời trước, hãy đợi hoặc bấm Esc để huỷ."))
            return
        self.busy = True
        self._cancel_requested = False
        if self._app is not None:
            self._app.refresh_interval = 0.12  # spinner quay khi đang chờ AI
        thread = threading.Thread(target=self._request_worker, args=(text,), daemon=True)
        thread.start()

    def _request_worker(self, text: str) -> None:
        timeout = max(60.0, float(self.cfg.get("request_timeout") or 180) * 2)
        reply = ""
        error = ""
        try:
            data = self._request("/chat", {"message": text}, timeout=timeout)
            reply = str(data.get("reply") or "")
        except ServiceError as exc:
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - không để thread chết im lặng
            error = f"Lỗi không xác định: {type(exc).__name__}: {exc}"
        finally:
            self.busy = False
            if self._app is not None:
                self._app.refresh_interval = None
        if error:
            self._add("error", rich_to_ansi(
                self._styled(f"⚠ {error}", "bold #ef4444"), width=self._width()))
            self._invalidate()
            return
        if not reply.strip():
            self._add("info", ui.dim("Space trả về câu trả lời rỗng, thử lại nhé."))
            self._invalidate()
            return
        self.message_count += 2
        self._stream_reply(reply)

    def _stream_reply(self, reply: str) -> None:
        chunks = split_chunks(reply)
        per_step = max(1, len(chunks) // 240)
        partial = ""
        with self._lock:
            self._blocks.append(("assistant", ""))
            index = len(self._blocks) - 1
        for i in range(0, len(chunks), per_step):
            if self._cancel_requested:
                partial += "\n… (đã dừng hiển thị theo yêu cầu)"
                break
            partial += "".join(chunks[i:i + per_step])
            with self._lock:
                self._blocks[index] = ("assistant", partial + "▌")
            self._invalidate()
            time.sleep(0.012)
        rendered = markdown_to_ansi(reply, width=self._width())
        if self._cancel_requested:
            rendered += ui.dim("\n(đã dừng hiển thị theo yêu cầu)")
        with self._lock:
            self._blocks[index] = ("assistant", rendered)
        self._invalidate()

    @staticmethod
    def _styled(text: str, style: str) -> Any:
        from rich.text import Text

        return Text(text, style=style)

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
            return
        if cmd == "theme":
            self.theme = "light" if self.theme == "dark" else "dark"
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
            self._add("info", rich_to_ansi(self._styled("\n".join(lines), "#a1a1aa"), width=self._width()))
            return
        if cmd == "new":
            try:
                self._request("/session/clear", {})
            except ServiceError as exc:
                self._info(f"Service báo lỗi: {exc}")
                return
            self.message_count = 0
            with self._lock:
                self._blocks.clear()
            self._add("info", rich_to_ansi(self._banner(), width=self._width()))
            return
        if cmd == "export":
            path = Path(arg or f"aiplus-{time.strftime('%Y%m%d-%H%M%S')}.md").expanduser()
            path = path if path.is_absolute() else (self.cwd / path)
            with self._lock:
                blocks = list(self._blocks)
            plain = []
            for kind, content in blocks:
                clean = re.sub(r"\x1b\[[0-9;]*m", "", content)
                plain.append(f"### {kind}\n{clean}" if kind != "user" else f"## Người dùng\n{clean}")
            path.write_text("\n\n".join(plain) + "\n", encoding="utf-8")
            self._info(f"Đã xuất hội thoại → {path}")
            return
        if cmd == "sessions":
            from aiplus.session import SessionStore

            names = SessionStore().list_names() if hasattr(SessionStore, "list_names") else []
            if not names:
                self._info("Chưa có phiên nào được lưu.")
            else:
                self._info("Phiên đã lưu: " + ", ".join(names))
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

    def _make_style(self) -> Any:
        from prompt_toolkit.styles import Style

        palette = PALETTE[self.theme]
        return Style.from_dict({
            "app": palette["app"],
            "conversation": palette["conversation"],
            "status": palette["status"],
            "status_mode": palette["status_mode"],
            "input": palette["input"],
            "prompt": palette["prompt"],
            "hint": palette["hint"],
            "frame": palette["frame"],
        })

    # -- chạy ------------------------------------------------------------- #
    def run(self) -> int:
        self._add("info", self._banner())
        app = self._build_app()
        app.run()
        print(ui.dim(f"Cảm ơn đã dùng AIPlus CLI. Service nền vẫn chạy ở {self.host}:{self.port} "
                     "(tắt bằng: aiplus serve --stop hoặc đóng tiến trình python đó)."))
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
                 ("model", "temperature", "top_p", "repetition_penalty", "show_stats")}
    overrides["cwd"] = str(gui.cwd)
    overrides["mode"] = gui.mode
    try:
        gui._request("/config", overrides)
    except ServiceError:
        pass
    return gui.run()


__all__ = ["AIPlusTUI", "run_tui", "rich_to_ansi", "markdown_to_ansi", "split_chunks", "trim_lines",
           "ServiceError", "SLASH_HELP"]
