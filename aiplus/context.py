"""Ghép ngữ cảnh gửi lên Space: tệp đính kèm + lịch sử hội thoại + yêu cầu hiện tại.

Space chỉ nhận {"text", "files"} nên mọi thứ phải gói vào `text`.
Luôn giữ: yêu cầu mới nhất (đầy đủ), tin nhắn người dùng đầu tiên, tối thiểu các lượt gần nhất.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from aiplus.util import human_bytes, is_binary, safe_rel

LANG_BY_SUFFIX = {
    ".py": "python", ".ts": "ts", ".tsx": "tsx", ".js": "javascript", ".jsx": "jsx",
    ".json": "json", ".md": "markdown", ".html": "html", ".css": "css", ".scss": "scss",
    ".java": "java", ".c": "c", ".h": "c", ".cpp": "cpp", ".go": "go", ".rs": "rust",
    ".rb": "ruby", ".php": "php", ".sh": "bash", ".ps1": "powershell", ".sql": "sql",
    ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".txt": "text",
}


def language_for(path: Path) -> str:
    return LANG_BY_SUFFIX.get(path.suffix.lower(), "text")


# Dấu hiệu của việc lập trình thật: có các từ này thì KHÔNG coi là câu hỏi thường.
_CODE_TASK_HINTS = (
    "code", "mã nguồn", "hàm", "function", "lớp", "class", "sửa", "fix", "lỗi", "bug",
    "viết chương trình", "tạo file", "tạo tệp", "python", "typescript", "javascript",
    "java ", "c++", "html", "css", "sql", "api", "file", "tệp", "dự án", "project",
    "git", "npm", "pip", "terminal", "shell", "lệnh", "database", "cơ sở dữ liệu",
)


def is_simple_question(text: str) -> bool:
    """True với câu chào hỏi/toán/hỏi đáp thường ngắn -> gửi nguyên văn, không gói ngữ cảnh lập trình.

    Trước đây mọi câu (kể cả "xin chào", "1+1=?") đều bị gói vào khung
    "### NGỮ CẢNH TỆP / ### YÊU CẦU HIỆN TẠI" khiến model vào vai viết mã cho cả câu thường.
    """
    stripped = str(text or "").strip()
    if not stripped or len(stripped) > 160:
        return False
    low = stripped.lower()
    if any(hint in low for hint in _CODE_TASK_HINTS):
        return False
    if "```" in stripped:
        return False
    # Đường dẫn tệp/thư mục kiểu src/app.py hay C:\\... cũng là việc lập trình.
    if "/" in stripped or "\\" in stripped:
        return False
    return True


def matches_ignore(rel: str, name: str, rules: Iterable[str]) -> bool:
    rel_posix = rel.replace("\\", "/")
    for rule in rules:
        rule = str(rule).strip()
        if not rule:
            continue
        if fnmatch.fnmatch(name, rule) or fnmatch.fnmatch(rel_posix, rule):
            return True
        if fnmatch.fnmatch(rel_posix, f"*/{rule}") or fnmatch.fnmatch(rel_posix, f"{rule}/*"):
            return True
    return False


@dataclass
class ContextBundle:
    files: list[Path] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (đường dẫn, lý do)

    def skipped_lines(self) -> list[str]:
        return [f"Bỏ qua {p}: {reason}" for p, reason in self.skipped]


class ContextBuilder:
    def __init__(self, cfg: dict[str, Any], cwd: Path | None = None) -> None:
        self.cfg = cfg
        self.cwd = Path(cwd or Path.cwd()).resolve()
        self.max_chars = int(cfg.get("max_context_chars") or 60000)
        self.max_file_bytes = int(cfg.get("max_file_bytes") or 262144)
        self.ignore: list[str] = list(cfg.get("ignore") or [])

    # -- thu thập tệp ----------------------------------------------------- #
    def _resolve(self, raw: str | Path) -> Path:
        p = Path(raw).expanduser()
        return p.resolve() if p.is_absolute() else (self.cwd / p).resolve()

    def collect(self, paths: Iterable[str | Path]) -> ContextBundle:
        """Mở rộng tệp/thư mục thành danh sách tệp, tôn trọng ignore + giới hạn kích thước.

        Tệp người dùng chỉ định tường minh: vẫn tôn trọng giới hạn nhị phân/kích thước
        (báo rõ lý do trong `skipped`) nhưng không áp dụng ignore.
        """
        bundle = ContextBundle()
        seen: set[Path] = set()

        def consider(path: Path, explicit: bool) -> None:
            path = path.resolve()
            if path in seen:
                return
            seen.add(path)
            rel = safe_rel(path, self.cwd)
            if not explicit and matches_ignore(rel, path.name, self.ignore):
                bundle.skipped.append((rel, "nằm trong danh sách ignore"))
                return
            if not path.is_file():
                bundle.skipped.append((rel, "không phải tệp"))
                return
            try:
                size = path.stat().st_size
            except OSError as exc:
                bundle.skipped.append((rel, f"không đọc được ({exc})"))
                return
            if size > self.max_file_bytes:
                bundle.skipped.append((rel, f"vượt quá {human_bytes(self.max_file_bytes)}"))
                return
            if is_binary(path):
                bundle.skipped.append((rel, "tệp nhị phân"))
                return
            bundle.files.append(path)

        for raw in paths or ():
            target = self._resolve(raw)
            if target.is_dir():
                for path in sorted(target.rglob("*")):
                    if path.is_file():
                        consider(path, explicit=False)
            elif target.exists():
                consider(target, explicit=True)
            else:
                bundle.skipped.append((str(raw), "không tồn tại"))
        return bundle

    def read(self, path: Path, limit: int | None = None) -> str:
        data = path.read_bytes()
        if limit is not None:
            data = data[:limit]
        return data.decode("utf-8", errors="replace")

    # -- ghép text gửi đi -------------------------------------------------- #
    def _file_sections(self, files: Iterable[Path], budget: int) -> tuple[str, int]:
        parts: list[str] = []
        used = 0
        dropped = 0
        for path in files:
            rel = safe_rel(path, self.cwd)
            try:
                size = path.stat().st_size
            except OSError:
                continue
            header = f"\n--- {rel} ({human_bytes(size)}, {language_for(path)}) ---\n"
            remaining = budget - used - len(header)
            if remaining <= 0:
                dropped += 1
                continue
            content = self.read(path, limit=self.max_file_bytes)
            if len(content) > remaining:
                content = content[:remaining] + "\n… (đã cắt bớt phần cuối tệp này)"
                dropped += 1
            parts.append(header + content)
            used += len(header) + len(content)
        return "".join(parts), dropped

    @staticmethod
    def _history_text(messages: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for msg in messages or []:
            role = str(msg.get("role", "")).upper()
            label = {"USER": "NGƯỜI DÙNG", "ASSISTANT": "TRỢ LÝ", "SYSTEM": "HỆ THỐNG"}.get(role, role)
            content = str(msg.get("content", "")).strip()
            if content:
                lines.append(f"{label}: {content}")
        return "\n".join(lines)

    def build_text(
        self,
        request: str,
        history: list[dict[str, Any]] | None = None,
        files: Iterable[Path] | None = None,
    ) -> str:
        """Gói (tệp + hội thoại + yêu cầu) vào 1 text không vượt max_context_chars.

        Yêu cầu mới luôn được giữ nguyên vẹn ở cuối; khi quá ngân sách sẽ lược
        lượt cũ và cắt phần cuối tệp, kèm ghi chú số phần đã lược.
        """
        budget = max(1000, self.max_chars)
        request = str(request)
        history = list(history or [])
        file_list = list(files or [])

        def compose(hist: list[dict[str, Any]], file_budget: int, note: str) -> str:
            sections: list[str] = []
            file_text, _ = self._file_sections(file_list, file_budget)
            if file_text.strip():
                sections.append(f"### NGỮ CẢNH TỆP{file_text}")
            hist_text = self._history_text(hist)
            if hist_text:
                sections.append(f"### HỘI THOẠI\n{hist_text}")
            if note:
                sections.append(note)
            sections.append(f"### YÊU CẦU HIỆN TẠI\n{request}")
            return "\n\n".join(sections)

        # Chừa chỗ cho yêu cầu + khung chữ cố định, còn lại chia cho tệp/hội thoại.
        overhead = 400
        inner_budget = max(0, budget - len(request) - overhead)
        file_budget = int(inner_budget * 0.6)

        trimmed = list(history)
        dropped_turns = 0
        while trimmed and len(compose(trimmed, file_budget, "")) > budget:
            # Bỏ lượt cũ nhất nhưng luôn giữ tin nhắn người dùng đầu tiên.
            first_user_idx = next((i for i, m in enumerate(trimmed) if m.get("role") == "user"), None)
            if len(trimmed) <= 1 or first_user_idx == 0 and len(trimmed) <= 2:
                break
            if first_user_idx == 0:
                del trimmed[1]
            else:
                del trimmed[0]
            dropped_turns += 1
            if dropped_turns > 1000:  # chặn tuyệt đối vòng vô hạn
                break

        note = f"[... đã lược bớt {dropped_turns} lượt hội thoại cũ để tiết kiệm ngữ cảnh ...]" if dropped_turns else ""
        text = compose(trimmed, file_budget, note)
        if len(text) > budget:
            # Cắt tệp mạnh hơn nữa: giảm dần ngân sách tệp.
            while len(text) > budget and file_budget > 0:
                file_budget = int(file_budget * 0.5)
                text = compose(trimmed, file_budget, note)
                if file_budget == 0:
                    break
        if len(text) > budget:
            # Phương án cuối: giữ đuôi chứa yêu cầu mới nhất nguyên vẹn.
            tail = f"### YÊU CẦU HIỆN TẠI\n{request}"
            head = text[: max(0, budget - len(tail) - 50)]
            text = head + "\n… (đã cắt bớt)\n\n" + tail
        return text

    def estimate(self, text: str) -> tuple[int, int]:
        """(số ký tự, số token ước tính ~ chars/4)."""
        return len(text), max(0, len(text) // 4)
