"""Chế độ one-shot: `aiplus run "<yêu cầu>"` (và `aiplus "<yêu cầu>"`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Iterable

from aiplus import config as config_mod
from aiplus import patch as patch_mod, ui
from aiplus.backend import BackendError, AIPlusBackend
from aiplus.context import ContextBuilder, is_simple_question
from aiplus.prompts import prompt_for, system_prompt as default_system_prompt


def run_once(
    cfg: dict[str, Any],
    backend: AIPlusBackend,
    prompt: str | None = None,
    files: Iterable[str | Path] = (),
    use_stdin: bool = False,
    json_out: bool = False,
    apply_: bool = False,
    yes: bool = False,
    stream: bool | None = None,
    out_path: str | Path | None = None,
    cwd: Path | None = None,
    extra_instruction: str = "",
    system_prompt: str | None = None,
) -> tuple[int, str]:
    """Chạy 1 yêu cầu, in kết quả ra stdout. Trả (mã thoát, câu trả lời)."""
    cwd = Path(cwd or Path.cwd()).resolve()
    text = prompt or ""
    if use_stdin:
        stdin_text = sys.stdin.read()
        text = (text + "\n\n" + stdin_text).strip() if text else stdin_text.strip()
    if not text.strip():
        msg = "Thiếu yêu cầu. Ví dụ: aiplus run \"Viết hàm debounce bằng TypeScript\""
        if json_out:
            print(json.dumps({"error": msg}, ensure_ascii=False))
        else:
            print(ui.err(msg), file=sys.stderr)
        return 2, ""

    builder = ContextBuilder(cfg, cwd=cwd)
    bundle = builder.collect(list(files))
    for line in bundle.skipped_lines():
        if not json_out:
            print(ui.warn(line), file=sys.stderr)
    if not bundle.files and is_simple_question(text):
        built = text  # câu thường: gửi nguyên văn, không gói khung lập trình
    else:
        built = builder.build_text(text, history=[], files=bundle.files)
    extra = system_prompt if system_prompt is not None else str(cfg.get("system_prompt") or "")
    if system_prompt is None and config_mod.is_stale_default_prompt(extra):
        extra = default_system_prompt(str(cfg.get("language") or "vi"))
    if system_prompt is None and not bundle.files and is_simple_question(text):
        extra = prompt_for(text, str(cfg.get("language") or "vi"))
    if extra_instruction:
        extra = (extra + "\n\n" + extra_instruction).strip()

    try:
        if stream and sys.stdout.isatty() and not json_out:
            with ui.Spinner("Đang suy nghĩ (Space có thể cần 1–2 phút để khởi động)"):
                reply = backend.chat(built, files=[str(p) for p in bundle.files],
                                     model=str(cfg.get("model") or "") or None, extra=extra,
                                     temperature=cfg.get("temperature"), top_p=cfg.get("top_p"),
                                     repetition_penalty=cfg.get("repetition_penalty"),
                                     show_stats=cfg.get("show_stats"))
            print()
            ui.typewriter(reply)
        else:
            reply = backend.chat(built, files=[str(p) for p in bundle.files],
                                 model=str(cfg.get("model") or "") or None, extra=extra,
                                 temperature=cfg.get("temperature"), top_p=cfg.get("top_p"),
                                 repetition_penalty=cfg.get("repetition_penalty"),
                                 show_stats=cfg.get("show_stats"))
            if json_out:
                print(json.dumps({"reply": reply}, ensure_ascii=False))
            else:
                print(reply)
    except BackendError as exc:
        if json_out:
            print(json.dumps({"error": exc.user_message}, ensure_ascii=False))
        else:
            print(ui.err(exc.user_message), file=sys.stderr)
        return 3, ""

    if out_path:
        target = Path(out_path).expanduser()
        target = target.resolve() if target.is_absolute() else (cwd / target).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(reply, encoding="utf-8")
        if not json_out:
            print(ui.ok(f"Đã lưu kết quả → {target}"), file=sys.stderr)

    if apply_:
        blocks = [b for b in patch_mod.extract_code_blocks(reply) if b.path]
        if not blocks:
            if not json_out:
                print(ui.warn("Câu trả lời không có khối mã kèm path= nên không ghi tệp được."), file=sys.stderr)
        else:
            results = patch_mod.apply_blocks(
                blocks, cwd,
                confirm_fn=(lambda preview: True) if yes else (lambda preview: ui.confirm(f"Ghi {preview.get('path')}?")),
                auto=yes,
            )
            for result in results:
                if result.get("status") == "written" and not json_out:
                    print(ui.ok(f"Đã ghi {result['path']}"), file=sys.stderr)
    return 0, reply
