"""Phiên làm việc (session): lưu/đọc/xoá/xuất ra ~/.aiplus/sessions/<tên>.json.

Ghi an toàn: ghi tệp tạm rồi os.replace, tắt máy đột ngột không làm hỏng phiên.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiplus.util import atomic_write, now_iso, pretty_time, sessions_dir, slugify, stamp

_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def sanitize_name(name: str) -> str:
    cleaned = _NAME_RE.sub("-", str(name).strip()).strip("-._")
    return cleaned or "phien"


@dataclass
class Session:
    name: str
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    cwd: str = ""
    model: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    system_prompt: str = ""
    extra_instruction: str = ""
    files: list[str] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)

    @property
    def message_count(self) -> int:
        return len(self.messages)

    def add(self, role: str, content: str, cwd: str = "") -> None:
        self.messages.append({"role": role, "content": content, "ts": now_iso()})
        if cwd:
            self.cwd = cwd
        self.updated_at = now_iso()

    def total_chars(self) -> int:
        return sum(len(str(m.get("content", ""))) for m in self.messages)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "cwd": self.cwd,
            "model": self.model,
            "params": dict(self.params),
            "system_prompt": self.system_prompt,
            "extra_instruction": self.extra_instruction,
            "files": list(self.files),
            "messages": list(self.messages),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        return cls(
            name=str(data.get("name") or "phien"),
            created_at=str(data.get("created_at") or now_iso()),
            updated_at=str(data.get("updated_at") or now_iso()),
            cwd=str(data.get("cwd") or ""),
            model=str(data.get("model") or ""),
            params=dict(data.get("params") or {}),
            system_prompt=str(data.get("system_prompt") or ""),
            extra_instruction=str(data.get("extra_instruction") or ""),
            files=[str(f) for f in (data.get("files") or [])],
            messages=[dict(m) for m in (data.get("messages") or []) if isinstance(m, dict)],
        )


def new_session(
    cfg: dict[str, Any],
    cwd: Path | None = None,
    name: str | None = None,
    first_text: str = "",
) -> Session:
    cwd = Path(cwd or Path.cwd()).resolve()
    if not name:
        name = f"{stamp().lower()}-{slugify(first_text or 'chat')}"
    params = {
        "temperature": cfg.get("temperature", 0.7),
        "top_p": cfg.get("top_p", 0.95),
        "repetition_penalty": cfg.get("repetition_penalty", 1.1),
        "show_stats": cfg.get("show_stats", False),
    }
    return Session(
        name=sanitize_name(name),
        cwd=str(cwd),
        model=str(cfg.get("model") or ""),
        params=params,
        system_prompt=str(cfg.get("system_prompt") or ""),
        extra_instruction=str(cfg.get("extra_instruction") or ""),
    )


class SessionStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.dir = Path(directory) if directory else sessions_dir()

    def path_for(self, name: str) -> Path:
        # Chỉ lấy phần tên tệp, chặn duyệt thư mục "../".
        safe = sanitize_name(Path(str(name)).name)
        return self.dir / f"{safe}.json"

    def exists(self, name: str) -> bool:
        return self.path_for(name).exists()

    def save(self, session: Session) -> Path:
        session.name = sanitize_name(session.name)
        session.updated_at = now_iso()
        path = self.path_for(session.name)
        atomic_write(path, json.dumps(session.to_dict(), ensure_ascii=False, indent=2) + "\n")
        return path

    def load(self, name: str) -> Session | None:
        path = self.path_for(name)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        return Session.from_dict(data)

    def list_all(self) -> list[Session]:
        sessions: list[Session] = []
        if not self.dir.exists():
            return sessions
        for path in sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data, dict):
                sessions.append(Session.from_dict(data))
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    def delete(self, name: str) -> bool:
        path = self.path_for(name)
        if path.exists():
            path.unlink()
            return True
        return False

    def prune(self, days: int = 30) -> int:
        import time

        cutoff = time.time() - max(0, days) * 86400
        removed = 0
        if not self.dir.exists():
            return 0
        for path in self.dir.glob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed


def export_markdown(session: Session) -> str:
    label = {"user": "NGƯỜI DÙNG", "assistant": "TRỢ LÝ", "system": "HỆ THỐNG"}
    lines = [
        f"# Phiên AIPlus: {session.name}",
        "",
        f"- Tạo lúc: {pretty_time(session.created_at)}",
        f"- Cập nhật: {pretty_time(session.updated_at)}",
        f"- Thư mục làm việc: {session.cwd}",
        f"- Model: {session.model}",
        f"- Số tin nhắn: {session.message_count}",
        "",
    ]
    for msg in session.messages:
        role = label.get(str(msg.get("role", "")).lower(), str(msg.get("role", "")).upper())
        lines.append(f"## {role} — {pretty_time(str(msg.get('ts', '')))}")
        lines.append("")
        lines.append(str(msg.get("content", "")).strip())
        lines.append("")
    return "\n".join(lines)
