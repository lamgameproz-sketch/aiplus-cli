"""Background service của AIPlus CLI (kiểu server nội bộ của OpenCode).

`aiplus` khởi động service này ở chế độ nền (127.0.0.1:4096 mặc định) rồi
giao diện TUI nối vào qua HTTP. Service giữ trạng thái phiên, gọi AI qua Space
và phục vụ các endpoint JSON nhỏ cho TUI:

    GET  /health          -> {"ok": true, "version", "space", "model", "pid"}
    GET  /session         -> trạng thái phiên hiện tại (số tin nhắn, chế độ, cwd...)
    GET  /models          -> danh sách model từ Space (/list_models)
    GET  /session/messages-> các tin nhắn đang giữ trong service (để lưu phiên)
    POST /chat            -> {"message": "...", "files": [...]} : gửi 1 lượt, trả {"reply": "..."}
    POST /config          -> {"model"|"mode"|"cwd"|"temperature"|...: giá trị mới}
    POST /session/load    -> {"messages": [...]} : nạp lại 1 phiên đã lưu vào service
    POST /session/clear   -> xoá hội thoại của service
    POST /shutdown        -> tắt service

Chạy trực tiếp (không qua TUI):

    aiplus serve                 # chạy foreground, Ctrl+C để tắt
    aiplus serve --port 4096
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from aiplus import __version__, config as config_mod
from aiplus.backend import BackendError, AIPlusBackend

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4096
SERVICE_NAME = "aiplus"


class ServiceState:
    """Trạng thái dùng chung giữa các request (thread-safe bằng lock)."""

    def __init__(self, cfg: dict[str, Any], cwd: Path | None = None,
                 backend: Any | None = None) -> None:
        self.cfg = dict(cfg)
        self.cwd = Path(cwd or Path.cwd()).resolve()
        self.backend = backend if backend is not None else AIPlusBackend(cfg=self.cfg)
        self.ai_mode = str(self.cfg.get("ai_mode") or "fast")
        self.lock = threading.Lock()
        self.messages: list[dict[str, str]] = []
        self.mode = "build"
        self.started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self.last_error = ""

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "ok": True,
                "service": SERVICE_NAME,
                "version": __version__,
                "space": self.cfg.get("space"),
                "model": self.cfg.get("model"),
                "mode": self.mode,
                "ai_mode": self.ai_mode,
                "cwd": str(self.cwd),
                "messages": len(self.messages),
                "started_at": self.started_at,
                "last_error": self.last_error,
                "pid": os.getpid(),
            }

    def chat(self, message: str, files: Any = None) -> str:
        from aiplus.context import is_simple_question
        from aiplus.mode_prompts import ai_mode_prompt

        text = str(message or "").strip()
        if not text:
            return ""
        # Chỉ giữ tệp còn tồn tại; gửi kèm để Space xử lý ảnh/PDF/mã nguồn.
        file_list = [str(f) for f in (files or []) if str(f) and Path(str(f)).expanduser().exists()]
        with self.lock:
            self.messages.append({"role": "user", "content": text})
            history = list(self.messages)
        simple = is_simple_question(text)
        if simple:
            built = text
        else:
            from aiplus.context import ContextBuilder

            built = ContextBuilder(self.cfg, cwd=self.cwd).build_text(text, history=history[:-1], files=[])
        # 2 chế độ AI: Fast (prompt ngắn) hoặc Thinking (prompt đầy đủ người dùng đã chọn).
        system = ai_mode_prompt(self.ai_mode)
        try:
            from aiplus.chat import MODE_INSTRUCTIONS

            if not simple and MODE_INSTRUCTIONS.get(self.mode):
                system = f"{system}\n\n{MODE_INSTRUCTIONS[self.mode].strip()}"
        except Exception:  # noqa: BLE001 - thiếu module chat cũng không được làm hỏng service
            pass
        try:
            reply = self.backend.chat(
                built,
                files=file_list,
                model=str(self.cfg.get("model") or "") or None,
                extra=system,
                temperature=self.cfg.get("temperature"),
                top_p=self.cfg.get("top_p"),
                repetition_penalty=self.cfg.get("repetition_penalty"),
                show_stats=self.cfg.get("show_stats"),
            )
        except BackendError as exc:
            with self.lock:
                self.last_error = exc.user_message
                self.messages.pop()  # lượt lỗi không giữ trong lịch sử
            raise
        with self.lock:
            self.messages.append({"role": "assistant", "content": reply})
            self.last_error = ""
        return reply

    def clear(self) -> None:
        with self.lock:
            self.messages.clear()
            self.last_error = ""

    def messages_snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(m) for m in self.messages]

    def load_messages(self, messages: Any) -> int:
        """Nạp lại lịch sử đã lưu (chỉ giữ role/content hợp lệ). Trả số tin đã nạp."""
        clean: list[dict[str, Any]] = []
        for item in messages if isinstance(messages, list) else []:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "")
            content = item.get("content")
            if role in {"user", "assistant", "system"} and isinstance(content, str) and content.strip():
                entry = {"role": role, "content": content}
                if item.get("ts"):
                    entry["ts"] = str(item["ts"])
                clean.append(entry)
        with self.lock:
            self.messages = clean
            self.last_error = ""
        return len(clean)


def make_handler(state: ServiceState, shutdown_event: threading.Event | None = None):
    """Tạo lớp HTTP handler gắn với `state` (tách ra để test được)."""

    class Handler(BaseHTTPRequestHandler):
        server_version = f"AIPlus/{__version__}"

        # -- tiện ích ----------------------------------------------------- #
        def _send_json(self, payload: dict[str, Any], code: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return {}
            return data if isinstance(data, dict) else {}

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - chữ ký thư viện
            if os.environ.get("AIPLUS_SERVICE_LOG"):
                sys.stderr.write("[service] " + (fmt % args) + "\n")

        # -- route -------------------------------------------------------- #
        def do_GET(self) -> None:  # noqa: N802 - tên bắt buộc của http.server
            path = self.path.rstrip("/")
            if path in {"", "/health", "/session"}:
                self._send_json(state.snapshot())
                return
            if path == "/session/messages":
                self._send_json({"ok": True, "messages": state.messages_snapshot()})
                return
            if path == "/models":
                try:
                    models = state.backend.list_models()
                except BackendError as exc:
                    self._send_json({"ok": False, "error": exc.user_message, "models": []}, 502)
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json({"ok": False, "error": f"Lỗi service: {exc}", "models": []}, 500)
                    return
                self._send_json({"ok": True, "models": models})
                return
            self._send_json({"ok": False, "error": f"Không có endpoint: {self.path}"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.rstrip("/")
            if path == "/chat":
                data = self._read_json()
                try:
                    reply = state.chat(str(data.get("message") or ""), files=data.get("files") or [])
                except BackendError as exc:
                    self._send_json({"ok": False, "error": exc.user_message}, 502)
                    return
                except Exception as exc:  # noqa: BLE001 - service không được chết vì 1 request
                    self._send_json({"ok": False, "error": f"Lỗi service: {type(exc).__name__}: {exc}"}, 500)
                    return
                self._send_json({"ok": True, "reply": reply})
                return
            if path == "/config":
                data = self._read_json()
                errors: list[str] = []
                with state.lock:
                    for key, value in data.items():
                        if key == "mode":
                            if str(value) in {"build", "plan", "ask"}:
                                state.mode = str(value)
                            else:
                                errors.append("mode chỉ nhận build|plan|ask")
                        elif key == "ai_mode":
                            text = str(value).strip().lower()
                            if text in {"fast", "thinking"}:
                                state.ai_mode = text
                                state.cfg["ai_mode"] = text
                            else:
                                errors.append("ai_mode chỉ nhận fast|thinking")
                        elif key == "cwd":
                            target = Path(str(value)).expanduser()
                            if target.is_dir():
                                state.cwd = target.resolve()
                            else:
                                errors.append(f"thư mục không tồn tại: {target}")
                        elif key in state.cfg:
                            try:
                                state.cfg[key] = config_mod.validate(key, value)
                            except config_mod.ConfigError as exc:
                                errors.append(str(exc))
                        else:
                            errors.append(f"không có khoá cấu hình '{key}'")
                payload = dict(state.snapshot())
                payload.update({"ok": not errors, "errors": errors})
                self._send_json(payload)
                return
            if path == "/session/load":
                data = self._read_json()
                loaded = state.load_messages(data.get("messages") or [])
                self._send_json({"ok": True, "loaded": loaded})
                return
            if path == "/session/clear":
                state.clear()
                self._send_json({"ok": True})
                return
            if path == "/shutdown":
                self._send_json({"ok": True, "bye": True})
                if shutdown_event is not None:
                    shutdown_event.set()
                return
            self._send_json({"ok": False, "error": f"Không có endpoint: {self.path}"}, 404)

    return Handler


def port_in_use(host: str, port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def service_info(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> dict[str, Any] | None:
    """Hỏi /health xem đã có service AIPlus đang chạy ở cổng đó chưa."""
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) and data.get("service") == SERVICE_NAME else None
    except Exception:  # noqa: BLE001 - chưa có service / cổng bận việc khác
        return None


def ensure_service(cfg: dict[str, Any], host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> dict[str, Any]:
    """Đảm bảo có service nền đang chạy; nếu chưa có thì tự khởi động tiến trình con.

    Trả về thông tin service (/health) để TUI hiển thị.
    """
    import subprocess

    info = service_info(host, port)
    if info:
        return info
    if port_in_use(host, port):
        return {"ok": False, "error": f"Cổng {port} đang bị chương trình khác chiếm."}
    log_dir = Path.home() / ".aiplus" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    out = open(log_dir / "service.log", "a", encoding="utf-8")  # noqa: SIM115 - giữ mở cho tiến trình con
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(
            [sys.executable, "-m", "aiplus", "serve", "--host", host, "--port", str(port)],
            stdin=subprocess.DEVNULL, stdout=out, stderr=out,
            cwd=str(Path.cwd()), **kwargs,
        )
    finally:
        out.close()
    deadline = time.time() + 20
    while time.time() < deadline:
        info = service_info(host, port)
        if info:
            return info
        time.sleep(0.25)
    return {"ok": False, "error": f"Service không phản hồi sau 20 giây (xem ~/.aiplus/logs/service.log)."}


def serve_forever(cfg: dict[str, Any], host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                  state: ServiceState | None = None) -> int:
    """Chạy service foreground cho tới khi Ctrl+C hoặc POST /shutdown."""
    state = state or ServiceState(cfg)
    shutdown_event = threading.Event()
    try:
        httpd = ThreadingHTTPServer((host, port), make_handler(state, shutdown_event))
    except OSError as exc:
        print(f"Không mở được cổng {host}:{port} ({exc}). Dùng: aiplus serve --port <cổng khác>", file=sys.stderr)
        return 1
    httpd.daemon_threads = True
    print(f"AIPlus service đang chạy tại http://{host}:{port}  (pid {os.getpid()})", file=sys.stderr)
    print("Ctrl+C để tắt.", file=sys.stderr)
    try:
        while not shutdown_event.is_set():
            httpd.handle_request()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
