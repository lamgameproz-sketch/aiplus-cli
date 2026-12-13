"""Tách khối mã trong câu trả lời, xem diff, ghi tệp kèm backup + undo.

Luồng an toàn: KHÔNG ghi khi chưa xác nhận (trừ khi auto_apply/--yes).
Mọi lần ghi đều backup vào ~/.aiplus/backups/<timestamp>/ kèm manifest.json.
Danh sách khôi phục hoàn toàn từ manifest (kể cả tệp mới tạo -> undo = xoá lại).
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from aiplus.util import atomic_write, backups_dir, read_text, safe_rel, stamp

FENCE_RE = re.compile(
    r"^```(?P<lang>[^\s`]*)(?P<meta>[^\n`]*)\n(?P<content>.*?)^```\s*$",
    re.MULTILINE | re.DOTALL,
)
PATH_META_RE = re.compile(r"path=([^\s]+)")
HEADER_PATH_RE = re.compile(r"(?:###\s+)?[`*]{1,2}([^`*]+\.[A-Za-z0-9]{1,10})[`*]{1,2}")
FILE_COMMENT_RE = re.compile(r"^\s*(?://|#)\s*(?:File:|file:)?\s*([^\s]+\.[A-Za-z0-9]{1,10})\s*$")


@dataclass
class CodeBlock:
    index: int
    lang: str
    path: str | None
    content: str


def _content_with_trailing_newline(content: str) -> str:
    return content if content.endswith("\n") or content == "" else content + "\n"


def extract_code_blocks(text: str) -> list[CodeBlock]:
    """Tìm mọi khối ```...```, cố gắng suy ra đường dẫn tệp mong muốn."""
    blocks: list[CodeBlock] = []
    lines = text.splitlines()
    # Vị trí bắt đầu (theo dòng) của mỗi fence để xem dòng ngay trước nó.
    for idx, match in enumerate(FENCE_RE.finditer(text), 1):
        lang = (match.group("lang") or "").strip()
        meta = match.group("meta") or ""
        content = match.group("content")
        path: str | None = None

        meta_match = PATH_META_RE.search(meta)
        if meta_match:
            path = meta_match.group(1).strip().strip("`\"'")
        else:
            start_line = text[: match.start()].count("\n")
            # Dòng ngay trước khối: ### `src/app.ts` hoặc **src/app.ts**
            for j in range(start_line - 1, max(-1, start_line - 4), -1):
                if j < 0 or j >= len(lines):
                    continue
                header_match = HEADER_PATH_RE.search(lines[j].strip())
                if header_match:
                    path = header_match.group(1).strip()
                    break
            # Dòng đầu khối: // File: src/app.ts  hoặc  # src/app.ts
            if not path and content.strip():
                first = content.splitlines()[0]
                comment_match = FILE_COMMENT_RE.match(first)
                if comment_match and lang.lower() not in {"diff", "patch"}:
                    path = comment_match.group(1).strip()
                    content = "\n".join(content.splitlines()[1:])
                    if content and not content.startswith("\n"):
                        content = content  # giữ nguyên phần còn lại
        blocks.append(
            CodeBlock(
                index=idx,
                lang=lang,
                path=path,
                content=_content_with_trailing_newline(content),
            )
        )
    return blocks


def resolve_block_path(block: CodeBlock, cwd: Path) -> Path:
    if not block.path:
        raise ValueError(f"Khối mã #{block.index} không có đường dẫn tệp (thêm 'path=...' vào fence).")
    raw = Path(block.path.strip()).expanduser()
    target = raw.resolve() if raw.is_absolute() else (cwd / raw).resolve()
    cwd_resolved = cwd.resolve()
    if target != cwd_resolved and cwd_resolved not in target.parents:
        raise ValueError(
            f"Từ chối ghi ra ngoài thư mục làm việc: {block.path} "
            f"(ngoài {cwd_resolved}). Hãy dùng đường dẫn tương đối trong dự án.")
    return target


def classify(target: Path) -> str:
    return "modify" if target.exists() else "create"


def make_diff(old: str, new: str, rel_path: str, context: int = 3) -> str:
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    diff = difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"a/{rel_path}", tofile=f"b/{rel_path}",
        n=context,
    )
    return "".join(diff)


def diff_stats(diff_text: str) -> tuple[int, int]:
    added = sum(1 for line in diff_text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff_text.splitlines() if line.startswith("-") and not line.startswith("---"))
    return added, removed


# --------------------------------------------------------------------------- #
# Backup / manifest
# --------------------------------------------------------------------------- #
def _manifest_path(stamp_dir: Path) -> Path:
    return stamp_dir / "manifest.json"


def _read_manifest(stamp_dir: Path) -> dict[str, Any]:
    path = _manifest_path(stamp_dir)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"created_at": datetime.now().astimezone().isoformat(timespec="seconds"), "files": []}


def _write_manifest(stamp_dir: Path, manifest: dict[str, Any]) -> None:
    atomic_write(_manifest_path(stamp_dir), json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


def backup_file(target: Path, cwd: Path, when: str | None = None, stamp_dir: Path | None = None) -> tuple[Path, Path]:
    """Copy tệp hiện tại (nếu có) vào thư mục backup và ghi manifest. Trả (stamp_dir, backup_path)."""
    when = when or stamp()
    root = stamp_dir or (backups_dir() / when)
    root.mkdir(parents=True, exist_ok=True)
    try:
        rel = target.resolve().relative_to(cwd.resolve())
    except ValueError:
        rel = Path(target.name)
    backup_path = root / rel
    existed = target.exists()
    if existed:
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup_path)
    manifest = _read_manifest(root)
    entry = {
        "path": str(rel).replace("\\", "/"),
        "backup": str(backup_path.resolve()),
        "existed": existed,
    }
    files = [f for f in manifest.get("files", []) if f.get("path") != entry["path"]]
    files.append(entry)
    manifest["files"] = files
    _write_manifest(root, manifest)
    return root, backup_path


def write_block(block: CodeBlock, cwd: Path, when: str | None = None) -> dict[str, Any]:
    """Ghi 1 khối mã (đã giả định người dùng đồng ý): backup trước, rồi ghi."""
    target = resolve_block_path(block, cwd)
    action = classify(target)
    old = read_text(target) if target.exists() else ""
    rel = safe_rel(target, cwd)
    diff = make_diff(old, block.content, rel)
    stamp_dir, backup_path = backup_file(target, cwd, when=when)
    atomic_write(target, block.content)
    added, removed = diff_stats(diff)
    return {
        "path": rel,
        "action": action,
        "diff": diff,
        "added": added,
        "removed": removed,
        "backup": str(backup_path),
        "stamp_dir": str(stamp_dir),
        "content": block.content,
    }


def preview_blocks(blocks: Iterable[CodeBlock], cwd: Path) -> list[dict[str, Any]]:
    """Xem trước diff của mọi khối có đường dẫn hợp lệ (khối lỗi được đánh dấu)."""
    previews: list[dict[str, Any]] = []
    for block in blocks:
        try:
            target = resolve_block_path(block, cwd)
        except ValueError as exc:
            previews.append({"index": block.index, "path": block.path, "action": "error",
                             "diff": "", "added": 0, "removed": 0, "error": str(exc), "block": block})
            continue
        action = classify(target)
        old = read_text(target) if target.exists() else ""
        rel = safe_rel(target, cwd)
        diff = make_diff(old, block.content, rel)
        added, removed = diff_stats(diff)
        previews.append({
            "index": block.index, "path": rel, "action": action, "diff": diff,
            "added": added, "removed": removed, "error": None, "block": block,
        })
    return previews


def apply_blocks(
    blocks: Iterable[CodeBlock],
    cwd: Path,
    confirm_fn: Callable[[dict[str, Any]], bool] | None = None,
    auto: bool = False,
) -> list[dict[str, Any]]:
    """Ghi các khối sau khi hỏi từng tệp (confirm_fn nhận preview, trả True = ghi).

    `auto=True` bỏ qua xác nhận. Trả danh sách kết quả (kèm trạng thái skipped/error).
    """
    when = stamp()
    results: list[dict[str, Any]] = []
    previews = preview_blocks(blocks, cwd)
    for preview in previews:
        if preview.get("error"):
            results.append({**preview, "status": "error"})
            continue
        if not auto and confirm_fn is not None and not confirm_fn(preview):
            results.append({**preview, "status": "skipped"})
            continue
        result = write_block(preview["block"], cwd, when=when)
        results.append({**preview, **result, "status": "written"})
    return results


# --------------------------------------------------------------------------- #
# Undo
# --------------------------------------------------------------------------- #
def list_backups() -> list[dict[str, Any]]:
    root = backups_dir()
    if not root.exists():
        return []
    entries: list[dict[str, Any]] = []
    for stamp_dir in sorted([p for p in root.iterdir() if p.is_dir()], reverse=True):
        manifest = _read_manifest(stamp_dir)
        files = manifest.get("files") or []
        if files:
            entries.append({
                "stamp": stamp_dir.name,
                "dir": str(stamp_dir),
                "created_at": manifest.get("created_at", ""),
                "files": files,
            })
    return entries


def restore_last(cwd: Path) -> list[str]:
    """Khôi phục lần ghi gần nhất: tệp cũ được copy lại, tệp mới tạo bị xoá."""
    backups = list_backups()
    if not backups:
        return []
    latest = backups[0]
    restored: list[str] = []
    for entry in latest["files"]:
        rel_path = str(entry.get("path", ""))
        target = (cwd / rel_path).resolve()
        if entry.get("existed"):
            backup_path = Path(str(entry.get("backup", "")))
            if backup_path.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_path, target)
                restored.append(rel_path)
        else:
            if target.exists():
                target.unlink()
                restored.append(f"{rel_path} (đã xoá vì mới tạo)")
    return restored
