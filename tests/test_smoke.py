"""Test offline cho AIPlus CLI - khong goi mang, khong can HF token."""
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


def test_parser_co_du_lenh_chinh():
    from aiplus.cli import build_parser

    parser = build_parser()
    assert parser.prog == "aiplus"
    args = parser.parse_args(["run", "xin chao", "--json"])
    assert args.command == "run"
    assert args.json is True
