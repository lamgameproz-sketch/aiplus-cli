"""Test offline cho AIPlus CLI - khong goi mang, khong can HF token."""
import pytest

import aiplus
from aiplus import config as config_mod
from aiplus.backend import AIPlusBackend
from aiplus.patch import extract_code_blocks
from aiplus.tools import grep, read_file, write_file


def test_version_va_ten_app():
    assert aiplus.__app_name__ == "aiplus"
    assert aiplus.__version__


def test_config_mac_dinh_dung_tham_so_space(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "aiplus-home"))
    cfg = config_mod.load()
    assert cfg["space"] == "lamgamepro1/CodeGo"
    assert cfg["model"] == "CDG-1.5"
    assert cfg["temperature"] == 0.7
    assert cfg["top_p"] == 0.95
    assert cfg["repetition_penalty"] == 1.1
    assert cfg["show_stats"] is False  # tat dong thong ke nhu lenh mau goc


def test_extract_code_blocks_lay_duoc_path():
    text = "Day la code:\n\n```python path=hello.py\nprint('xin chao')\n```\n"
    blocks = extract_code_blocks(text)
    assert len(blocks) == 1
    assert blocks[0].path == "hello.py"
    assert "xin chao" in blocks[0].content


def test_tools_ghi_doc_tim(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "aiplus-home"))
    work = tmp_path / "proj"
    work.mkdir()
    msg = write_file("hello.py", "print('xin chao')\n", cwd=work)
    assert "hello.py" in msg
    assert "xin chao" in read_file("hello.py", cwd=work)
    assert "hello.py:1" in grep("xin chao", cwd=work)


def test_backend_mock_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "aiplus-home"))
    monkeypatch.setenv("AIPLUS_MOCK", "1")
    backend = AIPlusBackend(cfg=config_mod.load())
    reply = backend.chat("Viet ham debounce bang TypeScript")
    assert "AIPLUS_MOCK" in reply


def test_clean_reply_bo_think_va_dong_thua():
    from aiplus.backend import clean_reply

    raw = "<think>\nsuy luan noi bo khong duoc in ra\n</think>\n\n1 + 1 = 2.\n\n\n\nHet."
    assert clean_reply(raw) == "1 + 1 = 2.\n\nHet."
    # Dung mau output that Space da tra khi hoi "1+1=?": the <throw> la bien the cua <think>.
    raw_throw = "<throw>\n1 + 1 = 2\n</throw>\n\nThe answer is 2."
    assert clean_reply(raw_throw) == "The answer is 2."
    assert clean_reply(",Thank you for the greeting.") == "Thank you for the greeting."
    assert clean_reply("<thought>nhap nham</thought>1 + 1 = 2.") == "1 + 1 = 2."
    # Giua code van giu nguyen noi dung (chi bo the think nam ngoai).
    raw2 = "Day la code:\n\n```python\nprint('hi')\n```"
    assert "print('hi')" in clean_reply(raw2)


def test_chat_tu_goi_lai_khi_reply_rac(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "aiplus-home"))
    junk = "<themargin>Chào hỏi,</themargin>\n\n1. Kiểm soát kiến trúc " + ("x" * 220)
    fake_replies = iter([junk, "1 + 1 = 2."])
    calls = {"n": 0, "temps": []}

    class FakeClient:
        def predict(self, *args, **kwargs):
            calls["n"] += 1
            calls["temps"].append(args[3] if len(args) > 3 else None)
            return next(fake_replies)

    backend = AIPlusBackend(
        cfg=config_mod.load(),
        client_factory=lambda space, token: FakeClient(),
        mock=False,
    )
    assert backend.chat("1+1=?", extra="prompt goc") == "1 + 1 = 2."
    assert calls["n"] == 2  # lan 1 ra rac -> tu goi lai 1 lan sach
    assert calls["temps"][0] == 0.7 and calls["temps"][1] <= 0.2  # luot goi lai giam ngau hung


def test_nhan_dien_reply_rac_kieu_moi():
    from aiplus.backend import reply_looks_junk

    # Mau that Space vua tra: the tieng Viet la + van phong kien truc khong lien quan.
    junk = (
        "<thuôc cài đặt>: Don't ask questions beyond the ones I've received.\n\n"
        "Bạn là AIPlus CLI, tư duy: Chào hỏi. Luôn phân tích kiến trúc và hiệu năng."
    )
    assert reply_looks_junk(junk, "1+1=?")
    assert reply_looks_junk("<thuôc cài đặt>: xin chào", "xin chào")
    # Mau that vua gap: hoi "xin chào" ma model tra nham khong lien quan.
    assert reply_looks_junk("bó bó, đừng chướng bụng.", "xin chào")
    # Mau that: model nhai lai system prompt thay vi chao lai.
    assert reply_looks_junk("Bạn là AIPlus CLI, trợ lý lập trình người Việt.", "xin chào")
    # Cau tra loi sach khong bi bao rac oan: toan thuong, HTML thuong, so sanh <.
    assert not reply_looks_junk("1 + 1 = 2.", "1+1=?")
    assert not reply_looks_junk("Xin chào! Mình là AIPlus CLI.", "xin chào")
    assert not reply_looks_junk("Giá trị nhỏ hơn 5 là đúng.", "5 lớn hơn mấy?")


def test_prompt_ngan_cho_cau_thuong_va_day_du_cho_viec_code():
    from aiplus.prompts import SHORT_PROMPT, prompt_for, system_prompt

    assert prompt_for("xin chào") == SHORT_PROMPT
    assert prompt_for("1+1=?") == SHORT_PROMPT
    full = prompt_for("Viết hàm debounce bằng TypeScript")
    assert full == system_prompt("vi") and len(full) > len(SHORT_PROMPT)


def test_ai_mode_mac_dinh_va_validate(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "home"))
    assert config_mod.load()["ai_mode"] == "fast"
    assert config_mod.validate("ai_mode", "THINKING") == "thinking"
    with pytest.raises(config_mod.ConfigError):
        config_mod.validate("ai_mode", "lung-tung")


def test_ai_mode_prompt_chon_dung():
    from aiplus.mode_prompts import FAST_PROMPT, THINKING_PROMPT, ai_mode_prompt

    assert ai_mode_prompt("fast") == FAST_PROMPT
    assert ai_mode_prompt("thinking") == THINKING_PROMPT
    assert ai_mode_prompt(None) == FAST_PROMPT
    assert len(THINKING_PROMPT) > len(FAST_PROMPT)
    assert "DANH TÍNH VÀ VAI TRÒ CỐT LÕI" in THINKING_PROMPT
    assert "Bạn là CodeGo" in FAST_PROMPT


def test_cau_thuong_khong_bi_ep_viet_code():
    from aiplus.context import is_simple_question

    assert is_simple_question("xin chào")
    assert is_simple_question("1+1=?")
    assert not is_simple_question("Viết hàm debounce bằng TypeScript")
    assert not is_simple_question("sửa lỗi file src/app.py")
    assert not is_simple_question("tạo project mới bằng python")


def test_config_tu_nang_cap_prompt_cu(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("AIPLUS_HOME", str(tmp_path / "aiplus-home"))
    home_dir = tmp_path / "aiplus-home"
    home_dir.mkdir(parents=True)
    old_prompt = (
        "Bạn là AIPlus, trợ lý lập trình chuyên nghiệp chạy trong terminal.\n"
        "Luôn trả lời bằng tiếng Việt trừ khi người dùng yêu cầu ngôn ngữ khác.\n"
        "2. Mọi đoạn mã phải nằm trong khối ``` kèm đúng ngôn ngữ."
    )
    (home_dir / "config.json").write_text(
        json.dumps({"version": 1, "system_prompt": old_prompt}, ensure_ascii=False),
        encoding="utf-8",
    )
    cfg = config_mod.load()
    assert cfg["version"] == 2
    assert "TUYỆT ĐỐI không viết mã nguồn" in cfg["system_prompt"]
    assert not config_mod.is_stale_default_prompt(cfg["system_prompt"])


def test_parser_co_du_lenh_chinh():
    from aiplus.cli import build_parser

    parser = build_parser()
    assert parser.prog == "aiplus"
    args = parser.parse_args(["run", "xin chao", "--json"])
    assert args.command == "run"
    assert args.json is True
