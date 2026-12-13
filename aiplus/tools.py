"""Công cụ cho agent/chat: list_dir, read_file, write_file, grep, glob, run_shell.

An toàn: run_shell chặn lệnh phá huỷ nguy hiểm; write_file chỉ ghi trong thư mục
làm việc và luôn backup qua patch trước khi ghi.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any, Iterable

from aiplus import patch as patch_mod
from aiplus.context import matches_ignore
from aiplus.util import human_bytes, is_binary, read_text, run_command, safe_rel

DANGEROUS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\brm\s+(-[^\n]*\s+)*-?rf\b\s*(/|~|\$HOME|\*)"), "rm -rf thư mục gốc/home"),
    (re.compile(r"\brm\s+-rf\b"), "rm -rf"),
    (re.compile(r"\b(format|mkfs|dd\s+if=)\b"), "định dạng/phá ổ đĩa"),
    (re.compile(r"\b(shutdown|reboot|halt|poweroff)\b"), "tắt/khởi động lại máy"),
    (re.compile(r"\bdel\s+/s\s+/q\b.*[a-z]:\\", re.I), "del /s /q ổ đĩa"),
    (re.compile(r"\brmdir\s+/s\b", re.I), "rmdir đệ quy"),
    (re.compile(r"(curl|wget)[^|]*\|\s*(sh|bash|zsh|powershell|pwsh)"), "tải script từ Internet rồi chạy ngay (curl | bash)"),
    (re.compile(r"\b(Invoke-Expression|iex)\b.*(http|DownloadString|Net\.WebClient)", re.I), "Invoke-Expression tải từ Internet"),
    (re.compile(r"\bgit\s+push\b.*--force\b"), "git push --force"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "git reset --hard (mất thay đổi chưa commit)"),
    (re.compile(r">\s*/dev/(sd|nvme|disk)"), "ghi trực tiếp lên ổ đĩa thô"),
]


class ToolError(RuntimeError):
    pass


def check_dangerous(cmd: str) -> str | None:
    """Trả lý do chặn nếu lệnh nguy hiểm, ngược lại None."""
    for pattern, reason in DANGEROUS:
        if pattern.search(cmd or ""):
            return reason
    return None


def _resolve(raw: str | Path, cwd: Path) -> Path:
    p = Path(raw).expanduser()
    return p.resolve() if p.is_absolute() else (cwd / p).resolve()


def list_dir(path: str | Path = ".", cwd: Path | None = None, depth: int = 2,
             ignore: Iterable[str] = ()) -> str:
    """Cây thư mục dạng chữ, tối đa `depth` cấp, bỏ qua mục trong ignore."""
    cwd = Path(cwd or Path.cwd()).resolve()
    root = _resolve(path, cwd)
    if not root.exists():
        raise ToolError(f"Không tồn tại: {path}")
    if root.is_file():
        return str(root)
    rules = list(ignore)
    lines: list[str] = [f"{root}/"]

    def walk(directory: Path, level: int, prefix: str) -> None:
        if level > depth:
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as exc:
            lines.append(f"{prefix}  ! {exc}")
            return
        for entry in entries:
            rel = safe_rel(entry, cwd)
            if matches_ignore(rel, entry.name, rules):
                continue
            branch = "└── " if entry is entries[-1] else "├── "
            suffix = "/" if entry.is_dir() else ""
            lines.append(f"{prefix}{branch}{entry.name}{suffix}")
            if entry.is_dir() and level < depth:
                walk(entry, level + 1, prefix + ("    " if entry is entries[-1] else "│   "))

    walk(root, 1, "")
    return "\n".join(lines)


def read_file(path: str | Path, cwd: Path | None = None, max_lines: int | None = None,
              numbered: bool = True) -> str:
    cwd = Path(cwd or Path.cwd()).resolve()
    target = _resolve(path, cwd)
    if not target.exists():
        raise ToolError(f"Không tồn tại tệp: {path}")
    if target.is_dir():
        raise ToolError(f"Đây là thư mục, không phải tệp: {path}")
    if is_binary(target):
        raise ToolError(f"Tệp nhị phân, không đọc dạng văn bản được: {path}")
    text = read_text(target)
    lines = text.splitlines()
    total = len(lines)
    if max_lines is not None and max_lines > 0:
        lines = lines[:max_lines]
    if numbered:
        width = len(str(total))
        body = "\n".join(f"{i + 1:>{width}} | {line}" for i, line in enumerate(lines))
    else:
        body = "\n".join(lines)
    if max_lines is not None and total > max_lines:
        body += f"\n… (còn {total - max_lines} dòng, đã giới hạn {max_lines} dòng)"
    return body


def write_file(path: str | Path, content: str, cwd: Path | None = None, mode: str = "overwrite") -> str:
    """Ghi tệp (backup trước). Chỉ ghi trong thư mục làm việc."""
    cwd = Path(cwd or Path.cwd()).resolve()
    target = _resolve(path, cwd)
    if target != cwd and cwd not in target.parents:
        raise ToolError(f"Từ chối ghi ra ngoài thư mục làm việc: {path}")
    block = patch_mod.CodeBlock(index=1, lang="", path=safe_rel(target, cwd), content=content)
    result = patch_mod.write_block(block, cwd)
    verb = "Đã tạo mới" if result["action"] == "create" else "Đã ghi đè"
    return f"{verb} {result['path']} (+{result['added']} -{result['removed']} dòng, backup: {result['backup']})"


def grep(pattern: str, path: str | Path = ".", cwd: Path | None = None,
         ignore: Iterable[str] = (), max_results: int = 100) -> str:
    """Tìm regex trong mã nguồn. Trả 'đường dẫn:dòng: nội dung' hoặc 'không khớp'."""
    cwd = Path(cwd or Path.cwd()).resolve()
    root = _resolve(path, cwd)
    if not root.exists():
        raise ToolError(f"Không tồn tại: {path}")
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise ToolError(f"Mẫu tìm không hợp lệ: {exc}") from exc
    rules = list(ignore)
    files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
    hits: list[str] = []
    for file_path in files:
        rel = safe_rel(file_path, cwd)
        if matches_ignore(rel, file_path.name, rules) or is_binary(file_path):
            continue
        try:
            lines = read_text(file_path).splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if regex.search(line):
                hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                if len(hits) >= max_results:
                    return "\n".join(hits) + f"\n… (đã dừng ở {max_results} kết quả)"
    return "\n".join(hits) if hits else f"Không tìm thấy kết quả cho: {pattern}"


def glob_files(pattern: str, cwd: Path | None = None, ignore: Iterable[str] = ()) -> list[str]:
    cwd = Path(cwd or Path.cwd()).resolve()
    rules = list(ignore)
    out: list[str] = []
    for path in sorted(cwd.rglob("*")):
        if not path.is_file():
            continue
        rel = safe_rel(path, cwd)
        if matches_ignore(rel, path.name, rules):
            continue
        if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(path.name, pattern):
            out.append(rel)
    return out


def run_shell(cmd: str, cwd: Path | None = None, timeout: int = 120) -> tuple[int, str]:
    """Chạy lệnh hệ thống sau khi đã kiểm tra danh sách đen. Trả (mã thoát, đầu ra)."""
    danger = check_dangerous(cmd)
    if danger:
        raise ToolError(f"Đã chặn lệnh nguy hiểm ({danger}): {cmd}")
    return run_command(cmd, cwd=Path(cwd or Path.cwd()), timeout=timeout)
