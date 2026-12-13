"""System prompt, prompt cho agent, mẫu ghép ngữ cảnh."""

from __future__ import annotations

from aiplus.config import DEFAULT_SYSTEM_PROMPT, DEFAULT_SYSTEM_PROMPT_EN

CONTEXT_HEADER = "### NGỮ CẠNH TỆP"
HISTORY_HEADER = "### HỘI THOẠI"
REQUEST_HEADER = "### YÊU CẦU HIỆN TẠI"


def system_prompt(language: str = "vi") -> str:
    return DEFAULT_SYSTEM_PROMPT if language == "vi" else DEFAULT_SYSTEM_PROMPT_EN


AGENT_RULES = """Bạn đang chạy ở CHẾ ĐỘ AGENT: bạn được phép yêu cầu công cụ để hoàn thành mục tiêu.
Mỗi lượt, bạn PHẢI trả về ĐÚNG MỘT khối JSON trong ```tool và không kèm gì khác, theo một trong các dạng:

{"tool":"list_dir","args":{"path":".","depth":2}}
{"tool":"read_file","args":{"path":"src/app.ts"}}
{"tool":"grep","args":{"pattern":"TODO","path":"src"}}
{"tool":"write_file","args":{"path":"src/a.ts","content":"<toàn bộ nội dung>","mode":"overwrite"}}
{"tool":"run_shell","args":{"cmd":"npm test"}}
{"tool":"finish","args":{"summary":"mô tả ngắn những gì đã làm"}}

Quy tắc:
- Không bịa kết quả công cụ. Chỉ yêu cầu công cụ, hệ thống sẽ trả kết quả thật.
- Đọc tệp trước khi sửa. Không ghi đè nếu chưa đọc.
- Khi đã xong, gọi "finish".
- Không thêm giải thích ngoài khối JSON."""


def agent_system(base_system: str) -> str:
    return f"{base_system}\n\n{AGENT_RULES}"


SUMMARY_PROMPT = (
    "Tóm tắt hội thoại sau thành ghi chú ngắn gọn bằng tiếng Việt: mục tiêu của người dùng, "
    "các quyết định đã chốt, tệp đã tạo/sửa, việc còn lại. Tối đa 20 dòng, không thêm lời chào."
)
