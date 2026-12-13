"""Chế độ Agent tự chủ nhiều bước (`aiplus agent "..."`).

Model (qua Space) trả về ĐÚNG MỘT khối JSON ```tool mỗi lượt; AIPlus thực thi
công cụ thật, đưa kết quả quay lại cho model, lặp tối đa --steps.
Ghi tệp và chạy shell LUÔN hỏi xác nhận (trừ --yes); --dry-run chỉ in hành động.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from aiplus import patch as patch_mod
from aiplus import tools as tools_mod
from aiplus.context import ContextBuilder
from aiplus.prompts import agent_system
from aiplus.util import truncate

TOOL_BLOCK_RE = re.compile(r"```tool\s*\n(.*?)```", re.DOTALL)
JSON_OBJ_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)


def parse_tool_call(text: str) -> dict[str, Any] | None:
    """Bóc JSON công cụ từ câu trả lời của model (ưu tiên khối ```tool)."""
    candidates: list[str] = []
    block = TOOL_BLOCK_RE.search(text or "")
    if block:
        candidates.append(block.group(1))
    candidates.append(text or "")
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except Exception:
            data = None
        if isinstance(data, dict) and "tool" in data:
            return data
        for obj in JSON_OBJ_RE.findall(candidate):
            try:
                data = json.loads(obj)
            except Exception:
                continue
            if isinstance(data, dict) and "tool" in data:
                return data
    return None


ConfirmFn = Callable[[str], bool]


class AgentRunner:
    def __init__(
        self,
        backend: Any,
        cfg: dict[str, Any],
        cwd: Path | None = None,
        confirm_fn: ConfirmFn | None = None,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        self.backend = backend
        self.cfg = cfg
        self.cwd = Path(cwd or Path.cwd()).resolve()
        self.output = output_fn
        if confirm_fn is None:
            from aiplus import ui

            confirm_fn = lambda q: ui.confirm(q)  # noqa: E731
        self.confirm: ConfirmFn = confirm_fn
        self.ignore: list[str] = list(cfg.get("ignore") or [])

    # -- thực thi 1 công cụ ------------------------------------------------ #
    def _execute(self, call: dict[str, Any], dry_run: bool, yes: bool) -> tuple[str, bool]:
        """Trả (kết quả dạng chữ để gửi lại model, có phải 'finish' không)."""
        tool = str(call.get("tool", "")).strip()
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        try:
            if tool == "list_dir":
                return tools_mod.list_dir(args.get("path", "."), cwd=self.cwd,
                                          depth=int(args.get("depth") or 2), ignore=self.ignore), False
            if tool == "read_file":
                return tools_mod.read_file(args.get("path", ""), cwd=self.cwd,
                                           max_lines=int(args.get("max_lines") or 300)), False
            if tool == "grep":
                return tools_mod.grep(str(args.get("pattern", "")), args.get("path", "."),
                                      cwd=self.cwd, ignore=self.ignore), False
            if tool == "write_file":
                path = str(args.get("path", ""))
                content = str(args.get("content", ""))
                if not path:
                    return "Lỗi: write_file thiếu 'path'.", False
                block = patch_mod.CodeBlock(index=1, lang="", path=path, content=content)
                preview = patch_mod.preview_blocks([block], self.cwd)[0]
                if preview.get("error"):
                    return f"Lỗi: {preview['error']}", False
                summary = f"{preview['action']} {preview['path']} (+{preview['added']} -{preview['removed']} dòng)"
                if dry_run:
                    return f"[dry-run] Sẽ ghi: {summary}", False
                if not yes and not self.confirm(f"Ghi tệp {preview['path']} (+{preview['added']} -{preview['removed']} dòng)?"):
                    return f"Người dùng từ chối ghi {preview['path']}.", False
                result = patch_mod.write_block(block, self.cwd)
                return (
                    f"Đã ghi {result['path']} (+{result['added']} -{result['removed']} dòng, "
                    f"backup: {result['backup']})"), False
            if tool == "run_shell":
                cmd = str(args.get("cmd", "")).strip()
                if not cmd:
                    return "Lỗi: run_shell thiếu 'cmd'.", False
                blocked = tools_mod.check_dangerous(cmd)
                if blocked:
                    return f"Đã chặn lệnh nguy hiểm ({blocked}): {cmd}", False
                if dry_run:
                    return f"[dry-run] Sẽ chạy shell: {cmd}", False
                if not yes and self.cfg.get("confirm_shell", True) and not self.confirm(f"Chạy lệnh shell: {cmd} ?"):
                    return "Người dùng từ chối chạy lệnh shell.", False
                code, out = tools_mod.run_shell(cmd, cwd=self.cwd, timeout=120)
                return f"Mã thoát: {code}\n{truncate(out, 6000)}", False
            if tool == "finish":
                return str(args.get("summary") or "Hoàn thành."), True
            return (f"Công cụ không tồn tại: '{tool}'. Các công cụ hợp lệ: "
                    "list_dir, read_file, grep, write_file, run_shell, finish."), False
        except tools_mod.ToolError as exc:
            return f"Lỗi công cụ: {exc}", False
        except Exception as exc:  # noqa: BLE001 - agent không được chết vì 1 lỗi tool
            return f"Lỗi khi chạy công cụ '{tool}': {exc}", False

    # -- vòng lặp chính ---------------------------------------------------- #
    def run(
        self,
        goal: str,
        max_steps: int = 8,
        dry_run: bool = False,
        yes: bool = False,
        files: Iterable[str | Path] = (),
    ) -> dict[str, Any]:
        builder = ContextBuilder(self.cfg, cwd=self.cwd)
        bundle = builder.collect(files)
        file_text = ""
        if bundle.files:
            file_text, _ = builder._file_sections(bundle.files, int(self.cfg.get("max_context_chars") or 60000) // 2)

        system = agent_system(str(self.cfg.get("system_prompt") or ""))
        history: list[str] = []
        invalid_streak = 0
        actions: list[dict[str, Any]] = []
        success = False
        summary = ""

        for step in range(1, max(1, max_steps) + 1):
            prompt_parts = [f"MỤC TIÊU:\n{goal}"]
            if file_text.strip():
                prompt_parts.append(f"### NGỮ CẢNH TỆP{file_text}")
            if history:
                prompt_parts.append("### DIỄN BIẾN ĐÃ QUA\n" + "\n\n".join(history))
            prompt_parts.append(f"Đây là bước {step}/{max_steps}. Hãy trả về đúng 1 khối ```tool theo quy tắc.")
            prompt = "\n\n".join(prompt_parts)

            reply = self.backend.chat(
                prompt,
                files=[str(p) for p in bundle.files],
                extra=system,
            )
            call = parse_tool_call(reply)
            if call is None:
                invalid_streak += 1
                history.append(
                    f"[HỆ THỐNG] Lượt {step}: câu trả lời trước không chứa khối ```tool JSON hợp lệ "
                    f"(lỗi {invalid_streak}/3). Hãy trả về ĐÚNG MỘT khối ```tool, không kèm văn bản khác.")
                self.output(f"  ⚠ Bước {step}: model trả lời không đúng định dạng tool (lỗi {invalid_streak}/3).")
                if invalid_streak >= 3:
                    summary = "Model trả lời sai định dạng 3 lần liên tiếp, agent dừng."
                    break
                continue

            invalid_streak = 0
            tool_name = str(call.get("tool", "?"))
            self.output(f"  → Bước {step}: {tool_name} {json.dumps(call.get('args', {}), ensure_ascii=False)[:160]}")
            result_text, is_finish = self._execute(call, dry_run=dry_run, yes=yes)
            actions.append({"step": step, "tool": tool_name, "args": call.get("args", {}),
                            "result": truncate(result_text, 500)})
            if is_finish:
                success = True
                summary = result_text
                history.append(f"[KẾT QUẢ {tool_name}]\n{truncate(result_text, 2000)}")
                break
            history.append(f"[KẾT QUẢ {tool_name}]\n{truncate(result_text, 6000)}")
        else:
            summary = f"Hết {max_steps} bước mà chưa gọi finish."

        return {"success": success, "summary": summary, "actions": actions, "steps": len(actions)}
