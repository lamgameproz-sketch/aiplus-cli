"""Điểm vào dòng lệnh `aiplus`: argparse + điều phối subcommand.

    aiplus                              chat tương tác (mặc định)
    aiplus "Viết hàm debounce..."       hỏi 1 câu rồi thoát (run)
    aiplus run "..." --json             one-shot, JSON sạch cho script/CI
    aiplus agent "mục tiêu"             agent nhiều bước dùng công cụ thật
    aiplus models | auth | config | session | doctor | completion | undo
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from aiplus import __version__, config as config_mod, patch as patch_mod, ui
from aiplus.backend import BackendError, AIPlusBackend, map_exception
from aiplus.completion import get_completion
from aiplus.session import SessionStore, export_markdown, new_session
from aiplus.util import eprint, home, pretty_time, safe_rel, setup_console

SUBCOMMANDS = {"chat", "tui", "serve", "run", "agent", "models", "auth", "config", "session",
               "doctor", "completion", "undo"}


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="aiplus",
        description=("AIPlus CLI — trợ lý lập trình AI trong terminal, giao diện fullscreen kiểu OpenCode "
                     "(backend: HF Space lamgamepro1/CodeGo)."),
        epilog=("Ví dụ: aiplus (mở giao diện) · aiplus \"Viết hàm debounce bằng TypeScript\" · "
                "aiplus agent \"thêm trang đăng nhập\" · aiplus doctor"),
    )
    p.add_argument("--version", action="version", version=f"aiplus {__version__}")
    p.add_argument("--lang", choices=["vi", "en"], default=None, help="Ngôn ngữ giao diện (mặc định: cấu hình/vi)")
    p.add_argument("--no-color", action="store_true", help="Tắt màu (cũng tự tắt khi không phải TTY, hoặc biến NO_COLOR)")
    p.add_argument("--verbose", action="store_true", help="In thêm thông tin chẩn đoán khi lỗi")
    sub = p.add_subparsers(dest="command")

    pc = sub.add_parser("chat", help="Mở giao diện chat (mặc định khi không có lệnh)")
    pc.add_argument("--plain", action="store_true",
                    help="Dùng chat dòng lệnh cũ thay vì giao diện fullscreen (hoặc đặt AIPLUS_PLAIN=1)")
    pc.add_argument("--host", default="127.0.0.1", help="Địa chỉ background service (mặc định 127.0.0.1)")
    pc.add_argument("--port", type=int, default=4096, help="Cổng background service (mặc định 4096)")
    pc.add_argument("--model", help="Tên model (mặc định: cấu hình, hiện tại CDG-1.5)")
    pc.add_argument("--session", help="Tên phiên muốn mở/tạo")
    pc.add_argument("--system", help="System prompt cho phiên này")
    pc.add_argument("--extra", help="Yêu cầu bổ sung gửi kèm (tham số 3 của /chat)")
    pc.add_argument("--add", action="append", default=[], metavar="ĐƯỜNG_DẪN", help="Thêm tệp/thư mục vào ngữ cảnh (lặp được)")
    pc.add_argument("--temp", type=float, help="Temperature 0–2 (mặc định 0.7)")
    pc.add_argument("--top-p", type=float, help="Top P 0–1 (mặc định 0.95)")
    pc.add_argument("--rep", dest="rep", type=float, help="Repeat penalty 0.5–2 (mặc định 1.1)")
    pc.add_argument("--no-stream", action="store_true", help="Tắt hiệu ứng chảy chữ")
    pc.add_argument("--lang", choices=["vi", "en"], default=None)

    pt = sub.add_parser("tui", help="Mở giao diện fullscreen kiểu OpenCode (khởi động background service nếu cần)")
    pt.add_argument("--host", default="127.0.0.1")
    pt.add_argument("--port", type=int, default=4096)

    psv = sub.add_parser("serve", help="Chạy background service (HTTP nội bộ cho giao diện TUI)")
    psv.add_argument("--host", default="127.0.0.1", help="Địa chỉ lắng nghe (mặc định 127.0.0.1)")
    psv.add_argument("--port", type=int, default=4096, help="Cổng (mặc định 4096)")
    psv.add_argument("--stop", action="store_true", help="Tắt service đang chạy ở cổng này")

    pr = sub.add_parser("run", help="Hỏi 1 câu rồi thoát (dùng trong script/CI)")
    pr.add_argument("prompt", nargs="*", help="Yêu cầu gửi cho AI")
    pr.add_argument("--model", help="Tên model")
    pr.add_argument("--file", action="append", default=[], metavar="TỆP", help="Đính kèm tệp (lặp được)")
    pr.add_argument("--stdin", action="store_true", help="Đọc thêm ngữ cảnh từ stdin")
    pr.add_argument("--json", action="store_true", help="In JSON {\"reply\": ...} sạch, không màu/log")
    pr.add_argument("--out", help="Lưu câu trả lời vào tệp này")
    pr.add_argument("--apply", action="store_true", help="Xem diff khối mã và ghi sau khi xác nhận")
    pr.add_argument("--yes", action="store_true", help="Không hỏi xác nhận khi --apply")
    pr.add_argument("--no-stream", action="store_true", help="Tắt hiệu ứng chảy chữ")
    pr.add_argument("--extra", help="Yêu cầu bổ sung")
    pr.add_argument("--system", help="System prompt ghi đè cho lần chạy này")
    pr.add_argument("--temp", type=float)
    pr.add_argument("--top-p", type=float)
    pr.add_argument("--rep", dest="rep", type=float)
    pr.add_argument("--max-context-chars", type=int, help="Ngân sách ký tự ngữ cảnh")

    pa = sub.add_parser("agent", help="Chế độ tự chủ nhiều bước bằng công cụ thật")
    pa.add_argument("goal", nargs="+", help="Mục tiêu cần hoàn thành")
    pa.add_argument("--steps", type=int, default=8, help="Số bước tối đa (mặc định 8)")
    pa.add_argument("--yes", action="store_true", help="Tự đồng ý ghi tệp/chạy shell")
    pa.add_argument("--dry-run", action="store_true", help="Chỉ in hành động, không ghi/chạy thật")
    pa.add_argument("--dir", help="Thư mục làm việc")
    pa.add_argument("--model", help="Tên model")
    pa.add_argument("--file", action="append", default=[])

    pm = sub.add_parser("models", help="Liệt kê model từ Space (/list_models)")
    pm.add_argument("--refresh", action="store_true", help="Bỏ cache, hỏi Space lại")
    pm.add_argument("--json", action="store_true", help="In JSON")

    puff = sub.add_parser("auth", help="Đặt/kiểm tra token Hugging Face cho Space private")
    puff.add_argument("token", nargs="?", help="Token hf_xxx (đọc từ settings/tokens của Hugging Face)")
    puff.add_argument("--show", action="store_true", help="Hiện token dạng che")
    puff.add_argument("--clear", action="store_true", help="Xoá token đã lưu")
    puff.add_argument("--check", action="store_true", help="Kiểm tra kết nối bằng /list_models")

    pcfg = sub.add_parser("config", help="Xem/sửa cấu hình ~/.aiplus/config.json")
    pcfg.add_argument("action", choices=["get", "set", "unset", "list", "path", "edit"])
    pcfg.add_argument("key", nargs="?", help="Khoá cấu hình")
    pcfg.add_argument("value", nargs="?", help="Giá trị mới (cho set)")

    ps = sub.add_parser("session", help="Quản lý phiên làm việc đã lưu")
    ps.add_argument("action", choices=["list", "show", "new", "rm", "export", "prune"])
    ps.add_argument("name", nargs="?", help="Tên phiên")
    ps.add_argument("--out", help="Tệp đích cho export")
    ps.add_argument("--days", type=int, default=30, help="Cho prune: xoá phiên cũ hơn N ngày")
    ps.add_argument("--json", action="store_true")
    ps.add_argument("--yes", action="store_true", help="Không hỏi xác nhận khi rm/prune")

    pd = sub.add_parser("doctor", help="Chẩn đoán môi trường và kết nối Space")
    pd.add_argument("--json", action="store_true", help="In JSON")
    pd.add_argument("--offline", action="store_true", help="Không gọi mạng, chỉ kiểm tra máy/cấu hình")

    pcomp = sub.add_parser("completion", help="In script tự điền lệnh cho shell")
    pcomp.add_argument("shell", choices=["bash", "zsh", "powershell"])

    pu = sub.add_parser("undo", help="Khôi phục lần ghi tệp gần nhất từ backup")
    pu.add_argument("--list", action="store_true", help="Chỉ liệt kê các lần ghi đã backup")
    return p


def _apply_overrides(cfg: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    out = dict(cfg)
    lang = getattr(args, "lang", None)
    if lang:
        out["language"] = lang
    model = getattr(args, "model", None)
    if model:
        out["model"] = model
    extra = getattr(args, "extra", None)
    if extra is not None:
        out["extra_instruction"] = extra
    system = getattr(args, "system", None)
    if system is not None:
        out["system_prompt"] = system
    for attr, key in (("temp", "temperature"), ("top_p", "top_p"), ("rep", "repetition_penalty")):
        value = getattr(args, attr, None)
        if value is not None:
            out[key] = config_mod.validate(key, value)
    if getattr(args, "no_stream", False):
        out["stream"] = False
    max_chars = getattr(args, "max_context_chars", None)
    if max_chars is not None:
        out["max_context_chars"] = config_mod.validate("max_context_chars", max_chars)
    return out


# --------------------------------------------------------------------------- #
# Doctor
# --------------------------------------------------------------------------- #
def run_doctor(cfg: dict[str, Any], offline: bool = False) -> tuple[list[str], bool]:
    """Trả (các dòng báo cáo, môi trường có OK không). Không bao giờ ném lỗi ra ngoài."""
    rows: list[tuple[str, str, str]] = []  # (kiểm tra, kết quả, trạng thái ok/warn)

    def add(name: str, value: str, ok: bool = True) -> None:
        rows.append((name, value, "ok" if ok else "warn"))

    add("Python", sys.version.split()[0], sys.version_info >= (3, 10))
    try:
        gc_version = importlib.metadata.version("gradio_client")
    except Exception:
        gc_version = "CHƯA CÀI"
    add("gradio_client", gc_version, gc_version != "CHƯA CÀI")
    add("rich (tuỳ chọn)", "có" if importlib.util.find_spec("rich") else "không có (vẫn chạy tốt)",
        importlib.util.find_spec("rich") is not None)
    add("prompt_toolkit (tuỳ chọn)", "có" if importlib.util.find_spec("prompt_toolkit") else "không có (vẫn chạy tốt)",
        importlib.util.find_spec("prompt_toolkit") is not None)
    add("Đường dẫn config", str(config_mod.config_path()), config_mod.config_path().exists() or True)
    token = config_mod.get_token()
    env_token = bool(os.environ.get("AIPLUS_HF_TOKEN", "").strip())
    add("HF token", ("đã đặt qua env " + config_mod.mask(token)) if env_token else
        (("đã lưu " + config_mod.mask(token)) if token else "chưa đặt (Space public thì không cần)"), True)
    add("Space", str(cfg.get("space") or "lamgamepro1/CodeGo"))
    add("Model mặc định", str(cfg.get("model") or "CDG-1.5"))
    add("Sampling", f"temperature={cfg.get('temperature')}, top_p={cfg.get('top_p')}, "
                    f"repeat={cfg.get('repetition_penalty')}, show_stats={cfg.get('show_stats')}")
    cwd = Path.cwd()
    writable = os.access(cwd, os.W_OK)
    add(f"Thư mục làm việc ({cwd})", "ghi được" if writable else "KHÔNG ghi được", writable)
    add("AIPLUS_MOCK", "BẬT (offline giả lập)" if os.environ.get("AIPLUS_MOCK") else "tắt", True)

    connection_ok = True
    if offline:
        add("Kết nối Space", "bỏ qua (--offline)")
    else:
        fast_cfg = dict(cfg)
        fast_cfg["request_timeout"] = min(int(cfg.get("request_timeout") or 180), 30)
        backend = AIPlusBackend(cfg=fast_cfg)
        try:
            models = backend.list_models(force=True)
            if models:
                add("Kết nối Space", f"OK — lấy được {len(models)} model: {', '.join(models[:8])}")
            else:
                add("Kết nối Space", "/list_models trả rỗng (Space có thể chưa nạp model hoặc cần token)", False)
                connection_ok = False
        except BackendError as exc:
            add("Kết nối Space", f"Lỗi: {exc.user_message}", False)
            connection_ok = False

    lines: list[str] = []
    for name, value, status in rows:
        mark = ui.ok("✓") if status == "ok" else ui.warn("⚠")
        lines.append(f"  {mark} {name}: {value}")
    all_ok = all(status == "ok" for _, _, status in rows)
    if offline:
        # Offline chỉ coi là OK nếu các kiểm tra máy/cấu hình đều ổn.
        all_ok = connection_ok and os.access(Path.cwd(), os.W_OK) and gc_version != "CHƯA CÀI"
    lines.append(ui.ok("Môi trường OK.") if all_ok else ui.warn("Có mục cần xem ở trên (thường là mạng/token/Space đang ngủ)."))
    return lines, all_ok


# --------------------------------------------------------------------------- #
# Các lệnh con
# --------------------------------------------------------------------------- #
def cmd_models(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    backend = AIPlusBackend(cfg=cfg)
    try:
        models = backend.list_models(force=bool(args.refresh))
    except BackendError as exc:
        if args.json:
            print(json.dumps({"error": exc.user_message, "models": [], "active": cfg.get("model")}, ensure_ascii=False))
        else:
            eprint(ui.err(exc.user_message))
        return 3
    if args.json:
        print(json.dumps({"space": cfg.get("space"), "active": cfg.get("model"), "models": models}, ensure_ascii=False))
        return 0
    print(f"Model trên Space {cfg.get('space')} ({len(models)}):")
    for m in models:
        mark = ui.ok("● đang dùng") if m == str(cfg.get("model")) else ""
        print(f"  {m}  {mark}")
    if not models:
        print(ui.warn(f"Space trả rỗng. Model mặc định trong cấu hình: {cfg.get('model')} "
                      "(đổi bằng: aiplus config set model <tên>)"))
    print(ui.dim("Đổi model: aiplus run \"...\" --model <tên>  hoặc trong chat: /model <tên>"))
    return 0


def cmd_auth(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    if args.clear:
        config_mod.clear_token()
        print(ui.ok("Đã xoá token đã lưu trong config.json."))
        return 0
    if args.token:
        config_mod.set_token(args.token)
        print(ui.ok(f"Đã lưu token dạng che: {config_mod.mask(args.token)} → {config_mod.config_path()}"))
        print(ui.dim("Token đọc từ config chỉ ở máy này; muốn đặt qua env: $env:AIPLUS_HF_TOKEN = \"hf_...\" (PowerShell)."))
        return 0
    if args.check:
        fast_cfg = dict(cfg)
        fast_cfg["request_timeout"] = min(int(cfg.get("request_timeout") or 180), 60)
        backend = AIPlusBackend(cfg=fast_cfg)
        try:
            models = backend.list_models(force=True)
        except BackendError as exc:
            print(ui.err("Kiểm tra thất bại: " + exc.user_message))
            return 3
        print(ui.ok(f"Kết nối OK — Space trả về {len(models)} model."))
        return 0
    # --show hoặc không có token
    token = config_mod.get_token()
    source = "biến môi trường AIPLUS_HF_TOKEN" if os.environ.get("AIPLUS_HF_TOKEN") else "config.json"
    if token:
        print(f"Token ({source}): {config_mod.mask(token)}")
    else:
        print("Chưa đặt token (chỉ cần nếu Space là private).")
        print("Đặt bằng:  aiplus auth hf_xxxxxxxx")
        print("Hoặc env:  $env:AIPLUS_HF_TOKEN = \"hf_xxxxxxxx\"   # PowerShell, phiên hiện tại")
        print("Lấy token tại: https://huggingface.co/settings/tokens (quyền read là đủ)")
    return 0


def cmd_config(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    action = args.action
    if action == "path":
        print(config_mod.config_path())
        return 0
    if action == "list":
        print(ui.table(["Khoá", "Giá trị"], config_mod.describe(cfg)))
        print(ui.dim(f"Tệp cấu hình: {config_mod.config_path()} · Ghi đè bằng biến môi trường AIPLUS_MODEL, AIPLUS_TEMPERATURE,..."))
        return 0
    if action == "get":
        if not args.key:
            print(ui.err("Thiếu khoá. Xem danh sách: aiplus config list"))
            return 2
        value = cfg.get(args.key)
        if args.key in config_mod.SECRET_KEYS:
            value = config_mod.mask(str(value or ""))
        print(value)
        print(ui.dim(f"{args.key} = {value}"), file=sys.stderr)
        return 0
    if action == "set":
        if not args.key or args.value is None:
            print(ui.err("Cách dùng: aiplus config set <khoá> <giá trị>"))
            return 2
        try:
            value = config_mod.set_value(args.key, args.value)
        except config_mod.ConfigError as exc:
            print(ui.err(str(exc)))
            return 2
        shown = config_mod.mask(str(value)) if args.key in config_mod.SECRET_KEYS else value
        print(ui.ok(f"Đã đặt {args.key} = {shown}"))
        return 0
    if action == "unset":
        if not args.key:
            print(ui.err("Thiếu khoá."))
            return 2
        try:
            value = config_mod.unset(args.key)
        except config_mod.ConfigError as exc:
            print(ui.err(str(exc)))
            return 2
        print(ui.ok(f"Đã đặt lại {args.key} về mặc định ({value})."))
        return 0
    if action == "edit":
        editor = os.environ.get("EDITOR") or os.environ.get("VISUAL") or ("notepad" if os.name == "nt" else "vi")
        result = subprocess.run([editor, str(config_mod.config_path())])
        return result.returncode
    return 0


def cmd_session(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    store = SessionStore()
    action = args.action
    if action == "list":
        sessions = store.list_all()
        if args.json:
            print(json.dumps([s.to_dict() for s in sessions], ensure_ascii=False, indent=2))
            return 0
        if not sessions:
            print("Chưa có phiên nào. Bắt đầu chat: aiplus chat")
            return 0
        rows = []
        for s in sessions:
            try:
                size = store.path_for(s.name).stat().st_size
            except OSError:
                size = 0
            rows.append([s.name, s.model or "-", str(s.message_count),
                         pretty_time(s.updated_at), f"{size / 1024:.1f} KB"])
        print(ui.table(["Tên", "Model", "Số tin", "Cập nhật", "Kích thước"], rows))
        return 0
    if action == "new":
        session = new_session(cfg, name=args.name)
        store.save(session)
        print(ui.ok(f"Đã tạo phiên '{session.name}' → {store.path_for(session.name)}"))
        return 0
    if action == "show":
        if not args.name:
            print(ui.err("Thiếu tên phiên."))
            return 2
        session = store.load(args.name)
        if session is None:
            print(ui.err(f"Không tìm thấy phiên '{args.name}'."))
            return 1
        if args.json:
            print(json.dumps(session.to_dict(), ensure_ascii=False, indent=2))
            return 0
        print(f"Phiên: {session.name} · model: {session.model} · {session.message_count} tin nhắn")
        print(f"Cập nhật: {pretty_time(session.updated_at)} · Thư mục: {session.cwd}")
        for msg in session.messages:
            role = {"user": "NGƯỜI DÙNG", "assistant": "TRỢ LÝ"}.get(str(msg.get("role")), str(msg.get("role", "")).upper())
            print(f"\n[{role}] {msg.get('content', '')}")
        return 0
    if action == "rm":
        if not args.name:
            print(ui.err("Thiếu tên phiên."))
            return 2
        if not store.exists(args.name):
            print(ui.err(f"Không tìm thấy phiên '{args.name}'."))
            return 1
        if not args.yes and not ui.confirm(f"Xoá phiên '{args.name}'?"):
            print("Đã huỷ.")
            return 0
        store.delete(args.name)
        print(ui.ok(f"Đã xoá phiên '{args.name}'."))
        return 0
    if action == "export":
        if not args.name:
            print(ui.err("Thiếu tên phiên."))
            return 2
        session = store.load(args.name)
        if session is None:
            print(ui.err(f"Không tìm thấy phiên '{args.name}'."))
            return 1
        target = Path(args.out).expanduser() if args.out else Path(f"{session.name}.md")
        if not target.is_absolute():
            target = (Path.cwd() / target).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(export_markdown(session), encoding="utf-8")
        print(ui.ok(f"Đã xuất → {target}"))
        return 0
    if action == "prune":
        if not args.yes and not ui.confirm(f"Xoá các phiên cũ hơn {args.days} ngày?"):
            print("Đã huỷ.")
            return 0
        removed = store.prune(args.days)
        print(ui.ok(f"Đã xoá {removed} phiên cũ."))
        return 0
    return 0


def cmd_doctor(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    lines, ok = run_doctor(cfg, offline=bool(args.offline))
    if args.json:
        print(json.dumps({"ok": ok, "lines": [ui.strip_ansi(x) for x in lines]}, ensure_ascii=False, indent=2))
    else:
        print(ui.bold("AIPlus doctor — chẩn đoán môi trường:"))
        for line in lines:
            print(line)
    return 0 if ok else 1


def cmd_undo(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    backups = patch_mod.list_backups()
    if args.list:
        if not backups:
            print("Chưa có backup nào.")
            return 0
        rows = [[b["stamp"], b["created_at"], ", ".join(f.get("path", "") for f in b["files"])] for b in backups]
        print(ui.table(["Thời điểm", "Tạo lúc", "Tệp"], rows))
        return 0
    if not backups:
        print("Chưa có lần ghi tệp nào để hoàn tác.")
        return 0
    latest = backups[0]
    print(f"Lần ghi gần nhất ({latest['stamp']}): " + ", ".join(f.get("path", "") for f in latest["files"]))
    if not ui.confirm("Khôi phục các tệp này?"):
        print("Đã huỷ.")
        return 0
    restored = patch_mod.restore_last(Path.cwd())
    for path in restored:
        print(ui.ok(f"Đã khôi phục: {path}"))
    if not restored:
        print("Không khôi phục được tệp nào (kiểm tra thư mục backup).")
        return 1
    return 0


def _should_use_tui(args: argparse.Namespace) -> bool:
    """Giao diện fullscreen chỉ dùng khi có terminal thật và không có cờ cần chat cũ."""
    if getattr(args, "plain", False) or os.environ.get("AIPLUS_PLAIN"):
        return False
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    if getattr(args, "session", None) or getattr(args, "add", []) or getattr(args, "system", None) \
            or getattr(args, "extra", None):
        return False
    return importlib.util.find_spec("prompt_toolkit") is not None and importlib.util.find_spec("rich") is not None


def cmd_tui(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from aiplus.tui import run_tui

    return run_tui(cfg, host=args.host, port=args.port)


def cmd_serve(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from aiplus.server import serve_forever, service_info

    if args.stop:
        info = service_info(args.host, args.port)
        if not info:
            print(ui.warn(f"Không có AIPlus service nào đang chạy ở {args.host}:{args.port}."))
            return 1
        import urllib.request

        req = urllib.request.Request(
            f"http://{args.host}:{args.port}/shutdown", data=b"{}", method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception as exc:  # noqa: BLE001 - service có thể đã tắt ngay sau khi trả lời
            print(ui.dim(f"(service đóng kết nối khi tắt: {type(exc).__name__})"))
        print(ui.ok(f"Đã yêu cầu tắt service ở {args.host}:{args.port}."))
        return 0
    return serve_forever(cfg, host=args.host, port=args.port)


def cmd_chat(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from aiplus.chat import ChatREPL
    from aiplus.context import ContextBuilder

    if _should_use_tui(args):
        from aiplus.server import ensure_service
        from aiplus.tui import run_tui

        # `aiplus` trần không đi qua subparser chat nên Namespace không có --host/--port.
        host, port = str(getattr(args, "host", "127.0.0.1")), int(getattr(args, "port", 4096))
        service = ensure_service(cfg, host=host, port=port)
        if service.get("ok", True):
            return run_tui(cfg, host=host, port=port, cwd=Path.cwd(), service=service)
        if service.get("error"):
            print(ui.err(str(service["error"])))
            print(ui.dim("Chuyển sang chat dòng lệnh cũ…"))
        # service lỗi -> rơi xuống chat dòng lệnh cũ bên dưới

    store = SessionStore()
    session = None
    if getattr(args, "session", None):
        session = store.load(args.session)
        if session is None:
            session = new_session(cfg, name=args.session)
            store.save(session)
            print(ui.ok(f"Đã tạo phiên mới '{session.name}'."))
        else:
            print(ui.ok(f"Đã mở phiên '{session.name}' ({session.message_count} tin nhắn)."))
            # Áp tham số đã lưu trong phiên nếu người dùng không truyền cờ mới.
            for key in ("temperature", "top_p", "repetition_penalty", "show_stats"):
                if session.params.get(key) is not None and getattr(args, {"temperature": "temp", "top_p": "top_p", "repetition_penalty": "rep"}.get(key, key), None) is None:
                    cfg[key] = session.params[key]
            if session.model and not getattr(args, "model", None):
                cfg["model"] = session.model
            if session.system_prompt and not getattr(args, "system", None):
                cfg["system_prompt"] = session.system_prompt
            if session.extra_instruction and not getattr(args, "extra", None):
                cfg["extra_instruction"] = session.extra_instruction
    repl = ChatREPL(cfg, AIPlusBackend(cfg=cfg), session=session, store=store)
    add_paths = list(getattr(args, "add", []) or [])
    if add_paths:
        bundle = ContextBuilder(cfg, cwd=repl.cwd).collect(add_paths)
        for line in bundle.skipped_lines():
            print(ui.warn(line))
        for f in bundle.files:
            if f not in repl.context_files:
                repl.context_files.append(f)
        print(ui.ok(f"Đã đính kèm {len(bundle.files)} tệp từ --add."))
        repl._save()
    return repl.run()


def cmd_run(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from aiplus.run import run_once

    prompt = " ".join(args.prompt).strip()
    if not prompt and not args.stdin:
        print(ui.err("Cách dùng: aiplus run \"<yêu cầu>\" [--file <tệp>] [--json]"))
        return 2
    code, _reply = run_once(
        cfg, AIPlusBackend(cfg=cfg), prompt=prompt,
        files=list(args.file or []), use_stdin=bool(args.stdin), json_out=bool(args.json),
        apply_=bool(args.apply), yes=bool(args.yes),
        stream=not bool(getattr(args, "no_stream", False)),
        out_path=args.out, extra_instruction=str(args.extra or ""),
        system_prompt=args.system,
    )
    return code


def cmd_agent(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from aiplus.agent import AgentRunner

    cwd = Path(args.dir).expanduser().resolve() if args.dir else Path.cwd()
    if not cwd.is_dir():
        print(ui.err(f"Thư mục không tồn tại: {cwd}"))
        return 2
    runner = AgentRunner(AIPlusBackend(cfg=cfg), cfg, cwd=cwd)
    goal = " ".join(args.goal).strip()
    print(ui.bold(f"AIPlus agent — mục tiêu: {goal}"))
    print(ui.dim(f"Thư mục: {cwd} · tối đa {args.steps} bước" + (" · DRY-RUN (không ghi/chạy thật)" if args.dry_run else "")))
    result = runner.run(goal, max_steps=max(1, args.steps), dry_run=bool(args.dry_run),
                        yes=bool(args.yes), files=list(args.file or []))
    print()
    print(ui.table(
        ["Bước", "Công cụ", "Kết quả (rút gọn)"],
        [[str(a["step"]), a["tool"], a["result"]] for a in result["actions"]],
    ) if result["actions"] else "Agent chưa thực hiện bước nào.")
    if result["success"]:
        print(ui.ok(f"Hoàn thành: {result['summary']}"))
        print(ui.dim("Hoàn tác thay đổi (nếu có) bằng: aiplus undo"))
        return 0
    print(ui.warn(f"Chưa hoàn thành: {result['summary']}"))
    return 1


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    setup_console()
    raw = list(sys.argv[1:] if argv is None else argv)
    # `aiplus "câu hỏi..."` -> hiểu là `aiplus run "câu hỏi..."`
    if raw and raw[0] not in SUBCOMMANDS and not raw[0].startswith("-"):
        raw = ["run", *raw]
    parser = build_parser()
    args = parser.parse_args(raw)
    ui.configure(no_color=bool(getattr(args, "no_color", False)))
    if getattr(args, "verbose", False):
        os.environ.setdefault("AIPLUS_VERBOSE", "1")
    try:
        cfg = config_mod.resolved()
        cfg = _apply_overrides(cfg, args)
        if getattr(args, "verbose", False):
            cfg["log_level"] = "debug"
    except config_mod.ConfigError as exc:
        eprint(ui.err(str(exc)) if hasattr(ui, "err") else str(exc))
        return 2
    command = getattr(args, "command", None) or "chat"
    try:
        if command == "chat":
            return cmd_chat(args, cfg)
        if command == "tui":
            return cmd_tui(args, cfg)
        if command == "serve":
            return cmd_serve(args, cfg)
        if command == "run":
            return cmd_run(args, cfg)
        if command == "agent":
            return cmd_agent(args, cfg)
        if command == "models":
            return cmd_models(args, cfg)
        if command == "auth":
            return cmd_auth(args, cfg)
        if command == "config":
            return cmd_config(args, cfg)
        if command == "session":
            return cmd_session(args, cfg)
        if command == "doctor":
            return cmd_doctor(args, cfg)
        if command == "completion":
            print(get_completion(args.shell))
            return 0
        if command == "undo":
            return cmd_undo(args, cfg)
        parser.print_help()
        return 2
    except BackendError as exc:
        eprint(ui.err(exc.user_message))
        if getattr(args, "verbose", False) and exc.original is not None:
            eprint(f"Chi tiết lỗi gốc: {type(exc.original).__name__}: {exc.original}")
        return 3
    except KeyboardInterrupt:
        eprint(ui.warn("\nĐã huỷ bởi người dùng (Ctrl+C)."))
        return 130
    except BrokenPipeError:
        return 0
    except Exception as exc:  # noqa: BLE001 - không in traceback thô cho người dùng thường
        if getattr(args, "verbose", False):
            import traceback

            traceback.print_exc()
        else:
            eprint(ui.err(f"Lỗi không xác định: {exc}"))
            eprint(ui.dim("Chạy lại với --verbose để xem chi tiết, hoặc: aiplus doctor"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
