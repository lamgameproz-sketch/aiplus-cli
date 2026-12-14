"""Chế độ chat tương tác (REPL) kiểu OpenCode: banner, spinner, streaming,
slash commands, đính kèm tệp, /apply xem diff trước khi ghi, /undo khôi phục.
"""

from __future__ import annotations

import difflib
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any, Callable

from aiplus import __version__, config as config_mod, patch as patch_mod, tools as tools_mod, ui
from aiplus.backend import BackendError, AIPlusBackend
from aiplus.context import ContextBuilder, is_simple_question
from aiplus.prompts import SUMMARY_PROMPT, system_prompt as default_system_prompt
from aiplus.session import Session, SessionStore, export_markdown
from aiplus.util import estimate_tokens, home, human_bytes, safe_rel

SLASH_COMMANDS: dict[str, str] = {
    "help": "Liệt kê mọi lệnh",
    "exit": "Thoát (tự lưu phiên)",
    "new [tên]": "Phiên làm việc mới",
    "save [tên]": "Lưu phiên hiện tại",
    "load <tên>": "Mở phiên đã lưu",
    "sessions": "Liệt kê các phiên",
    "clear": "Xoá hội thoại, giữ nguyên cài đặt",
    "model [tên]": "Xem/đổi model (không có tên: liệt kê để chọn)",
    "models": "Liệt kê model từ Space (/list_models)",
    "temp <0-2>": "Đổi temperature",
    "topp <0-1>": "Đổi top_p",
    "rep <0.5-2>": "Đổi repetition_penalty",
    "system [text|reset]": "Xem/đặt system prompt",
    "extra [text|reset]": "Xem/đặt 'yêu cầu bổ sung' (tham số 3 của /chat)",
    "mode build|plan|ask": "Đổi chế độ: build=sửa được, plan=chỉ lập kế hoạch, ask=hỏi đáp thuần",
    "fast": "Chế độ AI Fast: trả lời nhanh, prompt ngắn",
    "thinking": "Chế độ AI Thinking: suy luận kỹ, prompt đầy đủ",
    "add <đường dẫn>...": "Thêm tệp/thư mục vào ngữ cảnh",
    "drop <đường dẫn>|all": "Bỏ tệp khỏi ngữ cảnh",
    "files": "Danh sách tệp đang đính kèm",
    "context": "In đúng nội dung sẽ gửi lên Space",
    "ls [thư mục]": "Cây thư mục 2 cấp",
    "cat <tệp>": "In tệp kèm số dòng",
    "grep <mẫu> [thư mục]": "Tìm regex trong mã nguồn",
    "shell <lệnh>": "Chạy lệnh hệ thống (hỏi xác nhận)",
    "diff": "Xem diff các khối mã của câu trả lời gần nhất (không ghi)",
    "apply": "Xem diff rồi ghi tệp sau khi xác nhận từng tệp",
    "undo": "Khôi phục lần ghi tệp gần nhất",
    "init": "Nhờ AI tạo file AGENTS.md cho dự án",
    "review [tệp...]": "Review mã nguồn (bug/bảo mật/hiệu năng/style)",
    "compact": "Nén hội thoại thành bản tóm tắt, giảm ngữ cảnh",
    "stats": "Thống kê phiên: lượt, ký tự, token ước tính, tham số",
    "cost": "Giống /stats (Space không trả chi phí token thật)",
    "retry": "Gửi lại yêu cầu cuối cùng",
    "stream on|off": "Bật/tắt hiệu ứng chảy chữ",
    "lang vi|en": "Đổi ngôn ngữ giao diện",
    "cd <thư mục>": "Đổi thư mục làm việc",
    "pwd": "In thư mục làm việc hiện tại",
    "doctor": "Chẩn đoán môi trường nhanh",
    "export [tệp.md]": "Xuất hội thoại ra Markdown",
    "share": "Xuất phiên ra file .md trong ~/.aiplus/shares/",
    "version": "In phiên bản AIPlus",
}

MODE_INSTRUCTIONS = {
    "build": ("\n\n[CHẾ ĐỘ BUILD] Chỉ viết/sửa mã khi yêu cầu thật sự là việc lập trình; "
              "câu chào hỏi/toán/hỏi thường vẫn trả lời thường như system prompt chỉ dẫn, "
              "không tự biến thành bài lập trình."),
    "plan": ("\n\n[CHẾ ĐỘ PLAN] Chỉ lập kế hoạch đánh số chi tiết từng bước, "
             "KHÔNG sửa/tạo tệp, không khẳng định đã sửa. Cuối cùng nêu cách kiểm tra."),
    "ask": ("\n\n[CHẾ ĐỘ ASK] Chỉ hỏi đáp thuần: không đề xuất ghi tệp, không viết mã "
            "trừ khi người dùng trực tiếp yêu cầu mã."),
}


class ChatREPL:
    def __init__(
        self,
        cfg: dict[str, Any],
        backend: AIPlusBackend,
        cwd: Path | None = None,
        session: Session | None = None,
        store: SessionStore | None = None,
        input_fn: Callable[[str], str] = input,
    ) -> None:
        self.cfg: dict[str, Any] = dict(cfg)
        self.backend = backend
        self.cwd = Path(cwd or session.cwd or Path.cwd()).resolve() if session else Path(cwd or Path.cwd()).resolve()
        self.store = store or SessionStore()
        self.input_fn = input_fn
        self.session: Session = session or _fresh_session(self.cfg, self.cwd)
        self.context_files: list[Path] = []
        self.mode = "build"
        self.last_reply = ""
        self.last_user_text = ""
        self.stream: bool = bool(self.cfg.get("stream", True))
        self._first_message = self.session.message_count == 0
        # Khôi phục tệp đính kèm đã lưu trong phiên (chỉ giữ tệp còn tồn tại).
        for raw in self.session.files:
            p = Path(raw)
            resolved = p if p.is_absolute() else (self.cwd / p)
            if resolved.exists():
                self.context_files.append(resolved.resolve())

    # -- tiện ích ---------------------------------------------------------- #
    def _save(self) -> None:
        try:
            self.session.model = str(self.cfg.get("model") or self.session.model)
            self.session.params = {
                "temperature": self.cfg.get("temperature"),
                "top_p": self.cfg.get("top_p"),
                "repetition_penalty": self.cfg.get("repetition_penalty"),
                "show_stats": self.cfg.get("show_stats"),
            }
            self.session.system_prompt = str(self.cfg.get("system_prompt") or "")
            self.session.extra_instruction = str(self.cfg.get("extra_instruction") or "")
            self.session.files = [safe_rel(p, self.cwd) for p in self.context_files]
            self.session.cwd = str(self.cwd)
            self.store.save(self.session)
        except Exception:  # noqa: BLE001 - lưu phiên không được phép làm sập chat
            pass

    def _builder(self) -> ContextBuilder:
        return ContextBuilder(self.cfg, cwd=self.cwd)

    def _extra(self, mode: str | None = None, text: str = "") -> str:
        from aiplus.mode_prompts import ai_mode_prompt

        mode = mode or self.mode
        # 2 chế độ AI: Fast (prompt ngắn) hoặc Thinking (prompt đầy đủ).
        system = ai_mode_prompt(self.cfg.get("ai_mode"))
        custom = str(self.cfg.get("system_prompt") or "").strip()
        if custom and custom != config_mod.DEFAULTS["system_prompt"] \
                and not config_mod.is_stale_default_prompt(custom):
            parts = [system, custom]
        else:
            parts = [system]
        if str(self.cfg.get("extra_instruction") or "").strip():
            parts.append(f"YÊU CẦU BỔ SUNG CỦA NGƯỜI DÙNG:\n{self.cfg['extra_instruction']}")
        if MODE_INSTRUCTIONS.get(mode):
            parts.append(MODE_INSTRUCTIONS[mode].strip())
        return "\n\n".join(parts)

    def _build_request_text(self, text: str) -> tuple[str, list[Path], list[str]]:
        builder = self._builder()
        if self.mode == "ask":
            return text, [], []
        if not self.context_files and is_simple_question(text):
            # Câu chào/toán/hỏi thường: gửi nguyên văn, không gói khung lập trình
            # (tránh model tự viết mã + phân tích kiến trúc cho câu không cần mã).
            return text, [], []
        bundle_files = list(self.context_files)
        skipped: list[str] = []
        built = builder.build_text(text, history=self.session.messages, files=bundle_files)
        return built, bundle_files, skipped

    # -- gửi 1 lượt tới AI --------------------------------------------------- #
    def send_message(self, text: str, record_user: bool = True) -> str | None:
        text = text.strip()
        if not text:
            return None
        built, files, _skipped = self._build_request_text(text)
        model = str(self.cfg.get("model") or "")
        extra = self._extra(text=text)
        with ui.Spinner(f"Đang gửi tới Space lamgamepro1/CodeGo ({model}) — lần đầu Space ngủ có thể chờ 1–2 phút"):
            reply = self.backend.chat(
                built,
                files=[str(p) for p in files],
                model=model or None,
                extra=extra,
                temperature=self.cfg.get("temperature"),
                top_p=self.cfg.get("top_p"),
                repetition_penalty=self.cfg.get("repetition_penalty"),
                show_stats=self.cfg.get("show_stats"),
            )
        if record_user:
            self.session.add("user", text, cwd=str(self.cwd))
        self.session.add("assistant", reply, cwd=str(self.cwd))
        self.last_reply = reply
        self.last_user_text = text
        self._save()

        print()
        if self.stream and sys.stdout.isatty():
            ui.typewriter(reply)
        elif sys.stdout.isatty():
            ui.render_markdown(reply)
        else:
            print(reply)

        blocks = [b for b in patch_mod.extract_code_blocks(reply) if b.path]
        if blocks and self.mode == "build":
            print(ui.dim(f"💡 Phát hiện {len(blocks)} khối mã có đường dẫn tệp. "
                         "Gõ /diff để xem, /apply để ghi sau khi xác nhận."))
        return reply

    # -- các lệnh slash ------------------------------------------------------ #
    def handle_slash(self, raw: str) -> bool:
        """Trả True nếu nên thoát REPL."""
        try:
            parts = shlex.split(raw[1:].strip())
        except ValueError as exc:
            print(ui.err(f"Không đọc được lệnh: {exc}"))
            return False
        if not parts:
            return False
        cmd, args = parts[0].lower(), parts[1:]
        arg_text = " ".join(args)

        def usage(expected: str) -> None:
            print(ui.warn(f"Cách dùng: /{cmd} {expected}"))

        if cmd in {"exit", "quit", "q"}:
            self._save()
            print(ui.ok(f"Đã lưu phiên '{self.session.name}'. Tạm biệt!"))
            return True

        # --- trợ giúp / thông tin ---
        if cmd == "help":
            print(ui.bold("Lệnh trong AIPlus:"))
            for name, desc in SLASH_COMMANDS.items():
                print(f"  {ui.info('/' + name):<38} {desc}")
            print(ui.dim("Gõ chữ thường để chat ·_enter để gửi · dán nhiều dòng: :paste ... :end · kết thúc dòng bằng \\ để nối dòng"))
            return False
        if cmd == "version":
            print(f"AIPlus CLI v{__version__}")
            return False
        if cmd == "pwd":
            print(str(self.cwd))
            return False
        if cmd == "doctor":
            from aiplus.cli import run_doctor

            lines, _ok = run_doctor(self.cfg, offline=True)
            for line in lines:
                print(line)
            return False
        if cmd in {"stats", "cost"}:
            chars = self.session.total_chars()
            print(ui.table(
                ["Mục", "Giá trị"],
                [
                    ["Phiên", self.session.name],
                    ["Số lượt người dùng", str(sum(1 for m in self.session.messages if m.get("role") == "user"))],
                    ["Tổng tin nhắn", str(self.session.message_count)],
                    ["Tổng ký tự hội thoại", f"{chars:,}"],
                    ["Token ước tính (~chars/4)", f"~{estimate_tokens('x' * chars):,}"],
                    ["Model", str(self.cfg.get("model") or "")],
                    ["Temperature / Top P / Repeat", f"{self.cfg.get('temperature')} / {self.cfg.get('top_p')} / {self.cfg.get('repetition_penalty')}"],
                    ["Show stats", str(self.cfg.get("show_stats"))],
                    ["Tệp đính kèm", str(len(self.context_files))],
                    ["Chi phí", "Không tính được (Space không trả usage/token thật)"],
                ],
            ))
            return False

        # --- phiên ---
        if cmd == "new":
            from aiplus.session import new_session

            self.session = new_session(self.cfg, cwd=self.cwd, name=arg_text or None)
            self.context_files = []
            self.last_reply = ""
            self._save()
            print(ui.ok(f"Phiên mới: {self.session.name}"))
            return False
        if cmd == "save":
            if arg_text:
                self.session.name = arg_text
            self._save()
            print(ui.ok(f"Đã lưu phiên '{self.session.name}' → {self.store.path_for(self.session.name)}"))
            return False
        if cmd == "load":
            if not args:
                usage("<tên phiên>")
                return False
            loaded = self.store.load(args[0])
            if loaded is None:
                print(ui.err(f"Không tìm thấy phiên '{args[0]}'. Gõ /sessions để xem."))
                return False
            self.session = loaded
            self.context_files = []
            for raw in loaded.files:
                p = Path(raw)
                resolved = p if p.is_absolute() else (self.cwd / p)
                if resolved.exists():
                    self.context_files.append(resolved.resolve())
            self.cfg["model"] = loaded.model or self.cfg.get("model")
            print(ui.ok(f"Đã mở phiên '{loaded.name}' ({loaded.message_count} tin nhắn)."))
            return False
        if cmd == "sessions":
            rows = [[s.name, s.model or "-", str(s.message_count),
                     time.strftime("%d/%m/%Y %H:%M", time.localtime(Path(self.store.path_for(s.name)).stat().st_mtime))
                     if self.store.path_for(s.name).exists() else s.updated_at] for s in self.store.list_all()]
            print(ui.table(["Tên", "Model", "Tin", "Cập nhật"], rows) if rows else "Chưa có phiên nào.")
            return False
        if cmd == "clear":
            self.session.messages = []
            self.last_reply = ""
            self._save()
            print(ui.ok("Đã xoá hội thoại trong phiên hiện tại (vẫn giữ cài đặt)."))
            return False

        # --- model / sampling ---
        if cmd == "models":
            models = self._list_models()
            for m in models:
                mark = "●" if m == str(self.cfg.get("model")) else " "
                print(f"  {ui.ok(mark) if mark.strip() else ' '} {m}")
            if not models:
                print(ui.warn("Space chưa trả model nào — đang dùng mặc định từ cấu hình."))
            return False
        if cmd == "model":
            if not args:
                self.handle_slash("/models")
                picked = ui.pick("Chọn model theo số", self._list_models() or [str(self.cfg.get("model"))])
                if picked:
                    self._set_param("model", picked, persist=True)
                    print(ui.ok(f"Đã đổi model → {picked}"))
                return False
            self._set_param("model", args[0], persist=True)
            print(ui.ok(f"Đã đổi model → {args[0]}"))
            return False
        if cmd in {"temp", "topp", "rep"}:
            key = {"temp": "temperature", "topp": "top_p", "rep": "repetition_penalty"}[cmd]
            if not args:
                print(f"{key} hiện tại: {self.cfg.get(key)}")
                return False
            try:
                value = config_mod.validate(key, args[0])
            except config_mod.ConfigError as exc:
                print(ui.err(str(exc)))
                return False
            self._set_param(key, value, persist=True)
            print(ui.ok(f"Đã đặt {key} = {value} (sẽ dùng ở lượt gửi kế tiếp)"))
            return False
        if cmd == "system":
            if not args:
                print(str(self.cfg.get("system_prompt") or ""))
            elif arg_text == "reset":
                self.cfg["system_prompt"] = default_system_prompt(str(self.cfg.get("language") or "vi"))
                config_mod.set_value("system_prompt", self.cfg["system_prompt"])
                print(ui.ok("Đã đặt lại system prompt mặc định."))
            else:
                self.cfg["system_prompt"] = arg_text
                config_mod.set_value("system_prompt", arg_text)
                print(ui.ok("Đã đặt system prompt mới."))
            self._save()
            return False
        if cmd == "extra":
            if not args:
                print(repr(str(self.cfg.get("extra_instruction") or "")))
            elif arg_text == "reset":
                self.cfg["extra_instruction"] = ""
                config_mod.set_value("extra_instruction", "")
                print(ui.ok("Đã xoá yêu cầu bổ sung."))
            else:
                self.cfg["extra_instruction"] = arg_text
                config_mod.set_value("extra_instruction", arg_text)
                print(ui.ok("Đã đặt yêu cầu bổ sung (sẽ gửi ở tham số thứ 3 của /chat)."))
            self._save()
            return False
        if cmd == "lang":
            if not args or args[0] not in {"vi", "en"}:
                usage("vi|en")
                return False
            self._set_param("language", args[0], persist=True)
            self.cfg["system_prompt"] = default_system_prompt(args[0])
            config_mod.set_value("system_prompt", self.cfg["system_prompt"])
            print(ui.ok("Đã đổi ngôn ngữ giao diện → " + ("tiếng Việt" if args[0] == "vi" else "English") + "."))
            return False
        if cmd == "stream":
            if not args or args[0] not in {"on", "off"}:
                usage("on|off")
                return False
            self.stream = args[0] == "on"
            print(ui.ok(f"Hiệu ứng chảy chữ: {'bật' if self.stream else 'tắt'}"))
            return False
        if cmd == "mode":
            if not args or args[0] not in {"build", "plan", "ask"}:
                print(f"Chế độ hiện tại: {self.mode}. Cách dùng: /mode build|plan|ask")
                return False
            self.mode = args[0]
            print(ui.ok(f"Đã chuyển chế độ → {self.mode.upper()}"))
            return False
        if cmd in {"fast", "thinking"}:
            self.cfg["ai_mode"] = cmd
            try:
                config_mod.set_value("ai_mode", cmd)
            except Exception:  # noqa: BLE001 - không lưu được thì vẫn dùng trong phiên
                pass
            print(ui.ok(f"Chế độ AI → {cmd.upper()} "
                        + ("(prompt suy luận đầy đủ)" if cmd == "thinking" else "(trả lời nhanh)")))
            return False

        # --- ngữ cảnh tệp ---
        if cmd == "add":
            if not args:
                usage("<đường dẫn>...")
                return False
            bundle = self._builder().collect(args)
            for line in bundle.skipped_lines():
                print(ui.warn(line))
            added = 0
            for f in bundle.files:
                if f not in self.context_files:
                    self.context_files.append(f)
                    added += 1
            self._save()
            total = sum(p.stat().st_size for p in self.context_files if p.exists())
            print(ui.ok(f"Đã thêm {added} tệp. Tổng đang đính kèm: {len(self.context_files)} tệp ({human_bytes(total)})."))
            return False
        if cmd == "drop":
            if not args:
                usage("<đường dẫn>|all")
                return False
            if args[0] == "all":
                self.context_files = []
            else:
                target = (Path(args[0]).expanduser())
                target = target.resolve() if target.is_absolute() else (self.cwd / target).resolve()
                self.context_files = [p for p in self.context_files if p != target]
            self._save()
            print(ui.ok(f"Còn {len(self.context_files)} tệp đính kèm."))
            return False
        if cmd == "files":
            if not self.context_files:
                print("Chưa đính kèm tệp nào. Gõ /add <đường dẫn> để thêm.")
            for f in self.context_files:
                try:
                    size = f.stat().st_size
                except OSError:
                    size = 0
                print(f"  {safe_rel(f, self.cwd):<50} {human_bytes(size):>10}  ~{estimate_tokens('x' * size):,} token")
            return False
        if cmd == "context":
            built, _files, _ = self._build_request_text(self.last_user_text or "(chưa có yêu cầu)")
            print(f"--- Sẽ gửi {len(built):,} ký tự tới Space (cắt ở 8000 ký tự đầu để xem) ---")
            print(built[:8000])
            return False
        if cmd == "ls":
            try:
                print(tools_mod.list_dir(args[0] if args else ".", cwd=self.cwd, depth=2, ignore=self.cfg.get("ignore") or []))
            except tools_mod.ToolError as exc:
                print(ui.err(str(exc)))
            return False
        if cmd == "cat":
            if not args:
                usage("<tệp>")
                return False
            try:
                print(tools_mod.read_file(args[0], cwd=self.cwd, max_lines=200))
            except tools_mod.ToolError as exc:
                print(ui.err(str(exc)))
            return False
        if cmd == "grep":
            if not args:
                usage("<mẫu> [thư mục]")
                return False
            try:
                print(tools_mod.grep(args[0], args[1] if len(args) > 1 else ".",
                                     cwd=self.cwd, ignore=self.cfg.get("ignore") or []))
            except tools_mod.ToolError as exc:
                print(ui.err(str(exc)))
            return False
        if cmd == "shell":
            if not args:
                usage("<lệnh>")
                return False
            shell_cmd = arg_text
            danger = tools_mod.check_dangerous(shell_cmd)
            if danger:
                print(ui.err(f"Đã chặn lệnh nguy hiểm ({danger}): {shell_cmd}"))
                return False
            if self.cfg.get("confirm_shell", True) and not ui.confirm(f"Chạy lệnh: {shell_cmd} ?"):
                print("Đã huỷ.")
                return False
            code, out = tools_mod.run_shell(shell_cmd, cwd=self.cwd)
            print(out)
            print(ui.dim(f"Mã thoát: {code}"))
            return False
        if cmd == "cd":
            if not args:
                usage("<thư mục>")
                return False
            target = Path(args[0]).expanduser()
            target = target.resolve() if target.is_absolute() else (self.cwd / target).resolve()
            if not target.is_dir():
                print(ui.err(f"Thư mục không tồn tại: {args[0]}"))
                return False
            self.cwd = target
            self.session.cwd = str(target)
            self._save()
            print(ui.ok(f"Thư mục làm việc → {target}"))
            return False

        # --- diff / apply / undo ---
        if cmd in {"diff", "apply"}:
            return self._diff_or_apply(apply=(cmd == "apply"))
        if cmd == "undo":
            backups = patch_mod.list_backups()
            if not backups:
                print("Chưa có lần ghi tệp nào để hoàn tác.")
                return False
            latest = backups[0]
            print(f"Lần ghi gần nhất ({latest['stamp']}): " + ", ".join(f.get("path", "") for f in latest["files"]))
            if not ui.confirm("Khôi phục các tệp này về trạng thái trước đó?"):
                print("Đã huỷ.")
                return False
            restored = patch_mod.restore_last(self.cwd)
            for path in restored:
                print(ui.ok(f"Đã khôi phục: {path}"))
            print(ui.ok("Undo xong. Gõ /apply lại nếu muốn ghi tiếp."))
            return False

        # --- AI đặc biệt ---
        if cmd == "retry":
            if not self.last_user_text:
                print("Chưa có yêu cầu nào để gửi lại.")
                return False
            print(ui.dim("Đang gửi lại yêu cầu cuối…"))
            self._safe_send(self.last_user_text, record_user=False)
            return False
        if cmd == "init":
            self._safe_send(
                "Hãy tạo nội dung file AGENTS.md cho dự án hiện tại: mô tả cấu trúc thư mục, "
                "lệnh build/test, quy ước code và các lưu ý quan trọng. "
                "Trình bày toàn bộ AGENTS.md trong 1 khối ```md path=AGENTS.md "
                "để tôi dùng /apply ghi xuống, kèm giải thích ngắn bằng tiếng Việt.",
                record_user=True,
            )
            return False
        if cmd == "review":
            targets = " ".join(args) if args else None
            prompt = ("Review mã nguồn sau thật kỹ: chỉ ra bug, lỗ hổng bảo mật, vấn đề hiệu năng "
                      "và style, sắp xếp theo mức Nghiêm trọng / Cảnh báo / Thông tin, kèm đề xuất sửa cụ thể.")
            if targets:
                prompt += f" Tập trung vào: {targets} (các tệp này đã được liệt kê để đính kèm qua /add nếu cần)."
                bundle = self._builder().collect(args)
                for f in bundle.files:
                    if f not in self.context_files:
                        self.context_files.append(f)
            self._safe_send(prompt, record_user=True)
            return False
        if cmd == "compact":
            if self.session.message_count < 4:
                print("Hội thoại còn ngắn, chưa cần nén.")
                return False
            history_text = "\n\n".join(
                f"{m.get('role', '').upper()}: {m.get('content', '')}" for m in self.session.messages
            )
            print(ui.dim("Đang nén hội thoại…"))
            try:
                with ui.Spinner("Đang tóm tắt hội thoại"):
                    summary = self.backend.chat(
                        f"{SUMMARY_PROMPT}\n\n---\n{history_text[:30000]}",
                        model=str(self.cfg.get("model") or "") or None,
                        extra=str(self.cfg.get("system_prompt") or ""),
                        temperature=self.cfg.get("temperature"),
                        top_p=self.cfg.get("top_p"),
                        repetition_penalty=self.cfg.get("repetition_penalty"),
                        show_stats=self.cfg.get("show_stats"),
                    )
            except BackendError as exc:
                print(ui.err(exc.user_message))
                return False
            self.session.messages = [{
                "role": "user",
                "content": "TÓM TẮT HỘI THOẠI TRƯỚC ĐÓ (dùng làm ngữ cảnh, đừng lặp lại):\n" + summary.strip(),
                "ts": self.session.updated_at,
            }]
            self._save()
            print(ui.ok(f"Đã nén hội thoại còn 1 tin tóm tắt ({len(summary):,} ký tự)."))
            return False
        if cmd == "export":
            target = Path(args[0]).expanduser() if args else (self.cwd / f"{self.session.name}.md")
            target = target.resolve() if target.is_absolute() else (self.cwd / target).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(export_markdown(self.session), encoding="utf-8")
            print(ui.ok(f"Đã xuất hội thoại → {target}"))
            return False
        if cmd == "share":
            share_dir = home() / "shares"
            share_dir.mkdir(parents=True, exist_ok=True)
            target = share_dir / f"{self.session.name}.md"
            target.write_text(export_markdown(self.session), encoding="utf-8")
            print(ui.ok(f"Đã xuất bản chia sẻ cục bộ → {target}"))
            print(ui.dim("Gửi file này cho đồng nghiệp, hoặc để link/tải lên bằng cách của bạn."))
            return False

        # Lệnh lạ: gợi ý gần đúng rồi gửi như tin nhắn bình thường (assistant sẽ tự trả lời).
        close = difflib.get_close_matches(cmd, list(SLASH_COMMANDS) + [k.split()[0] for k in SLASH_COMMANDS], n=1)
        hint = f" Gõ /{close[0]} nếu bạn ý như vậy." if close else " Gõ /help để xem lệnh."
        print(ui.warn(f"Không có lệnh /{cmd}.{hint} (Đã gửi như tin nhắn bình thường.)"))
        self._safe_send(raw, record_user=True)
        return False

    # -- phụ trợ ------------------------------------------------------------ #
    def _set_param(self, key: str, value: Any, persist: bool = False) -> None:
        self.cfg[key] = value
        if persist:
            try:
                config_mod.set_value(key, value)
            except Exception:  # noqa: BLE001
                pass
        self._save()

    def _list_models(self) -> list[str]:
        try:
            models = self.backend.list_models()
        except BackendError as exc:
            print(ui.err(exc.user_message))
            return []
        return models or [str(self.cfg.get("model") or "")]

    def _safe_send(self, text: str, record_user: bool = True) -> None:
        try:
            self.send_message(text, record_user=record_user)
        except BackendError as exc:
            print(ui.err(exc.user_message))
        except KeyboardInterrupt:
            print(ui.warn("\nĐã huỷ lượt gửi này."))

    def _diff_or_apply(self, apply: bool) -> bool:
        source = self.last_reply
        if not source:
            print("Chưa có câu trả lời nào của AI. Hãy hỏi trước rồi mới /diff hoặc /apply.")
            return False
        blocks = patch_mod.extract_code_blocks(source)
        with_path = [b for b in blocks if b.path]
        if not with_path:
            print("Câu trả lời gần nhất không có khối mã nào kèm đường dẫn (thêm dạng ```ts path=src/app.ts).")
            for b in blocks:
                print(f"  Khối #{b.index} ({b.lang or '?'}) — chưa có path")
            return False
        previews = patch_mod.preview_blocks(with_path, self.cwd)
        for preview in previews:
            print()
            if preview.get("error"):
                print(ui.err(f"Khối #{preview['index']}: {preview['error']}"))
                continue
            verb = "Tạo mới" if preview["action"] == "create" else "Sửa"
            print(f"{ui.info(verb)} {ui.path_text(preview['path'])}  (+{preview['added']} -{preview['removed']} dòng)")
            if preview["diff"]:
                for line in preview["diff"].splitlines():
                    if line.startswith("+") and not line.startswith("+++"):
                        print(ui.ok(line))
                    elif line.startswith("-") and not line.startswith("---"):
                        print(ui.err(line))
                    else:
                        print(ui.dim(line))
        if not apply:
            print(ui.dim("\nĐây chỉ là xem trước. Gõ /apply để ghi sau khi xác nhận từng tệp."))
            return False
        if self.mode != "build":
            print(ui.warn(f"Đang ở chế độ {self.mode.upper()} — chuyển sang /mode build nếu muốn ghi tệp."))
            return False

        def ask_one(preview: dict[str, Any]) -> bool:
            if not self.cfg.get("confirm_write", True) or self.cfg.get("auto_apply"):
                return True
            return ui.confirm(f"Ghi {preview['path']}?")

        results = patch_mod.apply_blocks(
            with_path, self.cwd,
            confirm_fn=ask_one,
            auto=bool(self.cfg.get("auto_apply")),
        )
        for result in results:
            if result.get("status") == "written":
                print(ui.ok(f"Đã ghi {result['path']} (backup: {result.get('backup', '')})"))
            elif result.get("status") == "skipped":
                print(ui.warn(f"Bỏ qua {result.get('path')}"))
            elif result.get("status") == "error":
                print(ui.err(f"Lỗi ở {result.get('path')}: {result.get('error')}"))
        written = [r for r in results if r.get("status") == "written"]
        if written:
            print(ui.ok(f"Hoàn tất {len(written)} tệp. Hoàn tác bằng /undo nếu cần."))
        return False

    # -- vòng lặp REPL -------------------------------------------------------- #
    def _read_line(self, prompt: str) -> str:
        if self.input_fn is not input:
            return self.input_fn(prompt)
        # Lịch sử lệnh bằng prompt_toolkit nếu có (fallback input thường).
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.history import FileHistory

            if not hasattr(self, "_pt_session"):
                self._pt_session = PromptSession(history=FileHistory(str(home() / "history")))
            return self._pt_session.prompt(prompt)
        except Exception:  # noqa: BLE001 - không có prompt_toolkit vẫn chat tốt
            return input(prompt)

    def run(self) -> int:
        print(ui.banner(str(self.cfg.get("model") or ""), __version__, extra=f"{self.cwd}"))
        if self.backend.mock:
            print(ui.warn("Đang chạy AIPLUS_MOCK=1: trả lời giả lập offline, không gọi Space thật."))
        print(ui.dim("Chat tự do bằng tiếng Việt · /help xem lệnh · /exit thoát · /apply ghi mã từ câu trả lời"))
        last_interrupt = 0.0
        while True:
            try:
                line = self._read_line(ui.c("aiplus> ", "cyan", "bold") if False else "aiplus> ")
            except KeyboardInterrupt:
                now = time.time()
                if now - last_interrupt < 2.0:
                    self._save()
                    print(ui.ok("\nĐã thoát."))
                    return 0
                last_interrupt = now
                print(ui.warn("\nĐã huỷ dòng đang gõ. (Ctrl+C lần nữa trong 2 giây để thoát)"))
                continue
            except EOFError:
                self._save()
                print(ui.ok("Đã thoát."))
                return 0
            last_interrupt = 0.0
            line = line.rstrip("\n")
            # Nhiều dòng: kết thúc bằng \  hoặc :paste ... :end
            if line.strip() == ":paste":
                buffer: list[str] = []
                print(ui.dim("(Đang dán nhiều dòng — gõ :end để gửi)"))
                while True:
                    try:
                        nxt = self.input_fn("")
                    except (EOFError, KeyboardInterrupt):
                        break
                    if nxt.strip() == ":end":
                        break
                    buffer.append(nxt)
                line = "\n".join(buffer)
            else:
                while line.rstrip().endswith("\\"):
                    line = line.rstrip()[:-1]
                    try:
                        line += "\n" + self.input_fn("... ")
                    except (EOFError, KeyboardInterrupt):
                        break
            text = line.strip()
            if not text:
                continue
            if text.startswith("/"):
                try:
                    if self.handle_slash(text):
                        return 0
                except BackendError as exc:
                    print(ui.err(exc.user_message))
                except KeyboardInterrupt:
                    print(ui.warn("\nĐã huỷ."))
                continue
            self._safe_send(text, record_user=True)


def _fresh_session(cfg: dict[str, Any], cwd: Path) -> Session:
    from aiplus.session import new_session

    return new_session(cfg, cwd=cwd)


__all__ = ["ChatREPL", "SLASH_COMMANDS"]
