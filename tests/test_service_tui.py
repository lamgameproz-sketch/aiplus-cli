"""Test background service (HTTP thật trên cổng ngẫu nhiên) và các helper của TUI."""
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from aiplus import config as config_mod
from aiplus.server import ServiceState, make_handler
from aiplus.tui import markdown_to_ansi, rich_to_ansi, split_chunks, trim_lines


@pytest.fixture()
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIPLUS_MOCK", "1")
    state = ServiceState(config_mod.load(), cwd=tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield base, state
    finally:
        httpd.shutdown()
        httpd.server_close()


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post(base, path, payload):
    req = urllib.request.Request(
        base + path, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_health_va_session(service):
    base, _state = service
    data = _get(base, "/health")
    assert data["ok"] is True and data["service"] == "aiplus"
    assert data["model"] == "CDG-1.5"
    assert _get(base, "/session")["messages"] == 0


def test_chat_qua_service_roi_clear(service):
    base, _state = service
    data = _post(base, "/chat", {"message": "xin chào"})
    assert data["ok"] is True and "AIPLUS_MOCK" in data["reply"]
    assert _get(base, "/session")["messages"] == 2
    assert _post(base, "/session/clear", {})["ok"] is True
    assert _get(base, "/session")["messages"] == 0


def test_chat_kem_tep_qua_service(service, tmp_path):
    base, _state = service
    image = tmp_path / "anh.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    data = _post(base, "/chat", {"message": "xin chào", "files": [str(image)]})
    assert data["ok"] is True and data["reply"]


def test_session_load_va_messages(service):
    base, _state = service
    data = _post(base, "/session/load", {"messages": [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "b"},
        {"role": "bad", "content": "x"},
    ]})
    assert data["loaded"] == 2
    msgs = _get(base, "/session/messages")["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]


def test_phien_duoc_luu_va_mo_lai(service, tmp_path):
    base, _state = service
    from aiplus.session import new_session
    from aiplus.tui import AIPlusTUI

    host, port = base.replace("http://", "").split(":")
    gui = AIPlusTUI(config_mod.load(), host=host, port=int(port), service={"ok": True}, cwd=tmp_path)
    gui.session = new_session(config_mod.load(), cwd=tmp_path)
    gui.session.add("user", "xin chào")
    gui.session.add("assistant", "Chào bạn!")
    gui._save_session()
    name = gui.session.name
    assert gui.store.load(name) is not None
    gui._new_session()          # lưu phiên cũ, tạo phiên mới, xoá service
    gui._open_session(name)     # mở lại phiên đã lưu
    assert gui.session.name == name
    msgs = _get(base, "/session/messages")["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]


def test_service_dung_prompt_thinking(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "home"))
    from aiplus.mode_prompts import THINKING_PROMPT
    from aiplus.server import ServiceState

    class FakeBackend:
        def __init__(self):
            self.calls = []

        def chat(self, text, **kwargs):
            self.calls.append((text, kwargs))
            return "ok"

    state = ServiceState(config_mod.load(), cwd=tmp_path, backend=FakeBackend())
    state.ai_mode = "thinking"
    state.chat("xin chào")
    assert state.backend.calls[-1][1]["extra"] == THINKING_PROMPT


def test_tui_xac_nhan_y_n(tmp_path, monkeypatch):
    import threading

    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "home"))
    from aiplus.tui import AIPlusTUI

    gui = AIPlusTUI(config_mod.load())
    event = threading.Event()
    slot = {"event": event, "answer": False}
    gui._pending_confirm = slot
    assert gui._resolve_pending_confirm("y") is True
    assert event.is_set() and slot["answer"] is True and gui._pending_confirm is None


def test_tui_doi_ai_mode_fast_thinking(service):
    from aiplus.tui import AIPlusTUI

    base, state = service
    host, port = base.replace("http://", "").split(":")
    gui = AIPlusTUI(config_mod.load(), host=host, port=int(port), service={"ok": True})
    gui._set_ai_mode("thinking")
    assert gui.ai_mode == "thinking" and state.ai_mode == "thinking"
    assert config_mod.load()["ai_mode"] == "thinking"  # lưu lại cho lần chạy sau


def test_models_qua_service(service):
    base, _state = service
    data = _get(base, "/models")
    assert data["ok"] is True and data["models"] == ["CDG-1.5"]


def test_config_doi_mode_va_validate(service):
    base, state = service
    data = _post(base, "/config", {"mode": "plan"})
    assert data["ok"] is True and state.mode == "plan"
    bad = _post(base, "/config", {"mode": "lung-tung"})
    assert bad["ok"] is False and bad["errors"]
    invalid = _post(base, "/config", {"temperature": "abc"})
    assert invalid["ok"] is False


def test_tui_helpers_render_ansi():
    ansi = rich_to_ansi("AIPlus", width=60)
    assert "AIPlus" in ansi
    md = markdown_to_ansi("```python\nprint('hi')\n```", width=60)
    assert "print" in md
    chunks = split_chunks("Xin chào  AIPlus!\nDòng 2")
    assert "".join(chunks) == "Xin chào  AIPlus!\nDòng 2"
    long_text = "\n".join(f"dòng {i}" for i in range(10))
    assert trim_lines(long_text, max_lines=3).splitlines() == ["dòng 7", "dòng 8", "dòng 9"]


def test_aiplus_tran_khong_loi_thieu_host(tmp_path, monkeypatch):
    """`aiplus` trần (không subcommand) từng crash: Namespace thiếu .host/.port."""
    from aiplus import cli, server, tui

    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "home"))
    args = cli.build_parser().parse_args([])
    monkeypatch.setattr(cli, "_should_use_tui", lambda _a: True)
    monkeypatch.setattr(server, "ensure_service", lambda cfg, host, port: {"ok": True, "pid": 1})
    captured = {}

    def fake_run_tui(cfg, host="127.0.0.1", port=4096, cwd=None, service=None):
        captured.update(host=host, port=port)
        return 0

    monkeypatch.setattr(tui, "run_tui", fake_run_tui)
    assert cli.cmd_chat(args, config_mod.load()) == 0
    assert captured == {"host": "127.0.0.1", "port": 4096}


def test_should_use_tui_false_khi_khong_co_tty(monkeypatch):
    from aiplus.cli import _should_use_tui, build_parser

    args = build_parser().parse_args([])
    monkeypatch.delenv("AIPLUS_PLAIN", raising=False)
    # Trong pytest stdin/stdout không phải TTY -> luôn dùng chat dòng lệnh cũ.
    assert _should_use_tui(args) is False
