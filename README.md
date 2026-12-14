# AIPlus CLI

**Trợ lý lập trình AI trong terminal — kiểu OpenCode CLI, trả lời bằng tiếng Việt.**

AIPlus CLI dùng AI qua Hugging Face Space `lamgamepro1/CodeGo` (model mặc định `CDG-1.5`) bằng đúng
đoạn `gradio_client` chuẩn:

```python
from gradio_client import Client

client = Client("lamgamepro1/CodeGo")  # Space private: Client("...", token="hf_xxx")

print(client.predict(api_name="/list_models")["models"])

reply = client.predict(
    {"text": "Viết hàm debounce bằng TypeScript", "files": []},
    "CDG-1.5",   # tên model, lấy từ /list_models
    "",          # yêu cầu bổ sung
    0.7, 0.95, 1.1,
    False,       # tắt dòng thống kê
    api_name="/chat",
)
print(reply)
```

> Repo chính thức: <https://github.com/lamgameproz-sketch/aiplus-cli> (MIT — fork thoải mái).

---

## Tải xuống & cài đặt bằng GitHub (1 lệnh)

### Cách 1 — Cài thẳng từ GitHub, không cần clone (khuyến nghị)

Windows (PowerShell):

```powershell
python -m pip install "aiplus-cli @ git+https://github.com/lamgameproz-sketch/aiplus-cli.git"
aiplus --version
```

Linux / macOS:

```bash
python3 -m pip install "aiplus-cli @ git+https://github.com/lamgameproz-sketch/aiplus-cli.git"
aiplus --version
```

### Cách 2 — Clone repo về máy rồi cài (để sửa code tiếp)

```powershell
git clone https://github.com/lamgameproz-sketch/aiplus-cli.git
cd aiplus-cli
python -m pip install -e .
aiplus
```

Linux / macOS thay `python` bằng `python3`.

### Cách 3 — Tải ZIP từ GitHub rồi cài

Tải file ZIP tại: <https://github.com/lamgameproz-sketch/aiplus-cli/archive/refs/heads/main.zip>

Rồi giải nén và chạy:

```powershell
cd aiplus-cli
python -m pip install -e .
aiplus
```

### Cách 4 — Script cài đặt tự động (sau khi repo đã ở trên GitHub)

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/lamgameproz-sketch/aiplus-cli/main/install.ps1 | iex
```

Linux / macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/lamgameproz-sketch/aiplus-cli/main/install.sh | bash
```

Yêu cầu: Python **>= 3.10** và `git` (chỉ cần cho Cách 1–2). Các thư viện `gradio_client`, `rich`,
`prompt_toolkit` sẽ được tự tải khi cài.

---

## Bắt đầu nhanh

Space là **private**, nên cần token Hugging Face (quyền `read` là đủ).
Lấy token tại <https://huggingface.co/settings/tokens> rồi đặt 1 lần:

```powershell
aiplus auth hf_xxxxxxxxxxxx        # lưu token vào ~/.aiplus/config.json
aiplus auth --check                # kiểm tra kết nối bằng /list_models
```

Hoặc đặt qua biến môi trường (PowerShell: `$env:AIPLUS_HF_TOKEN = "hf_xxx"`).

Rồi chạy:

```powershell
aiplus                             # mở giao diện fullscreen (TUI) + background service
aiplus "Viết hàm debounce bằng TypeScript"
aiplus run "Viết hàm debounce bằng TypeScript" --json
aiplus agent "thêm trang đăng nhập vào dự án này"
aiplus models                      # liệt kê model từ Space (/list_models)
aiplus doctor                      # chẩn đoán môi trường + kết nối
aiplus doctor --offline            # chỉ kiểm tra máy, không gọi mạng
```

## Giao diện fullscreen + background service (kiểu OpenCode)

Chạy `aiplus` trong terminal thật sẽ:

1. Tự khởi động **background service** nội bộ (HTTP tại `127.0.0.1:4096`) nếu chưa có
   — giống server nền của OpenCode. Service là nơi duy nhất giữ kết nối AI, lịch sử hội
   thoại và cấu hình đang dùng.
2. Mở **giao diện fullscreen**: khung hội thoại cuộn được (Markdown + highlight cú pháp),
   thanh trạng thái (mode · model · thư mục · service · số tin · giờ), ô nhập có gợi ý lệnh
   `/` và lịch sử mũi tên lên/xuống.
3. Câu trả lời hiện dần từng đoạn như streaming, có spinner trong lúc chờ Space.

**Tab hội thoại + lưu dữ liệu:** thanh trên cùng là danh sách các cuộc hội thoại (tab), tab đang mở
được làm nổi bật, dấu `+` là cuộc mới. Mọi hội thoại tự lưu vào `~/.aiplus/sessions/*.json` sau mỗi
tin nhắn; lần sau mở `aiplus` sẽ tự mở lại hội thoại gần nhất.

**2 chế độ AI:** `Fast` (prompt ngắn, trả lời nhanh) và `Thinking` (prompt suy luận đầy đủ do người
dùng chọn). Đổi bằng `/fast`, `/thinking`, `/aimode fast|thinking` hoặc `Ctrl+X A`; lưu vào
`ai_mode` trong `~/.aiplus/config.json`.

**AI làm việc trên máy như OpenCode:** `/run <lệnh>` (hoặc gõ `!lệnh`) chạy shell thật; `/agent
<mục tiêu>` cho AI tự đọc/sửa tệp và chạy lệnh, mỗi thao tác ghi tệp/chạy lệnh đều hỏi `y/n`;
`/apply` duyệt diff rồi ghi các file AI vừa sinh; `/undo` khôi phục lần ghi gần nhất; `/grep`
tìm trong mã nguồn.

Phím tắt: `Enter` gửi · `Alt+Enter` xuống dòng · `Esc` huỷ lượt đang hiện · `Ctrl+L` xoá màn hình ·
`Ctrl+Y` copy câu trả lời gần nhất · `Ctrl+P` bảng lệnh · `Ctrl+X N` hội thoại mới · `Ctrl+X L`
chuyển hội thoại · `Ctrl+X M` đổi model · `Ctrl+X A` đổi Fast/Thinking · `PageUp/PageDown` cuộn hội thoại ·
`Ctrl+C` xoá dòng đang gõ (2 lần khi trống để thoát) · `Ctrl+D` thoát.

Lệnh trong giao diện: `/help /exit /clear /new /switch /rename /delete /save /model /models
/mode build|plan|ask /attach <tệp> /detach /copy /stats /service /theme /cd /pwd /ls /open
/export /sessions /doctor /version`.
`/attach` đính kèm ảnh hoặc tệp vào tin nhắn tiếp theo (Space nhận qua trường `files`).

Quản lý service trực tiếp:

```powershell
aiplus serve               # chạy service foreground (Ctrl+C để tắt)
aiplus serve --port 4097   # đổi cổng
aiplus serve --stop        # tắt service đang chạy
aiplus tui                 # chỉ mở giao diện (tự bật service nếu cần)
aiplus chat --plain        # dùng chat dòng lệnh cũ (hoặc đặt AIPLUS_PLAIN=1)
```

Service ghi log tại `~/.aiplus/logs/service.log`. Khi không có terminal thật (pipe, CI) hoặc
thiếu `rich`/`prompt_toolkit`, `aiplus` tự quay về chat dòng lệnh cũ.

## Lệnh chính

| Lệnh | Tác dụng |
|---|---|
| `aiplus` / `aiplus chat` | Mở giao diện fullscreen + background service (mặc định) |
| `aiplus tui` / `aiplus serve` | Chỉ mở giao diện / chỉ chạy background service (`--port`, `--stop`) |
| `aiplus "<câu hỏi>"` / `aiplus run "<câu hỏi>"` | Hỏi 1 câu rồi thoát — thêm `--json` cho script/CI, `--file <tệp>` để đính kèm |
| `aiplus agent "<mục tiêu>"` | Agent tự chủ nhiều bước bằng công cụ thật (`--steps`, `--dry-run`, `--yes`) |
| `aiplus models` | Liệt kê model từ Space qua `/list_models` (`--refresh`, `--json`) |
| `aiplus auth [token]` | Đặt / xem che / xoá / kiểm tra token HF (`--show`, `--clear`, `--check`) |
| `aiplus config list` | Xem cấu hình `~/.aiplus/config.json`; `config set <khoá> <giá trị>` để sửa |
| `aiplus session list` | Quản lý phiên làm việc đã lưu (`show/new/rm/export/prune`) |
| `aiplus doctor` | Chẩn đoán Python, thư viện, cấu hình và kết nối Space |
| `aiplus undo [--list]` | Khôi phục lần ghi tệp gần nhất (mọi lần ghi đều có backup) |
| `aiplus completion powershell` | In script tự điền lệnh cho shell (`bash`/`zsh`/`powershell`) |

Tham số toàn cục: `--lang vi|en`, `--no-color`, `--verbose`. Chạy `aiplus --help` để xem tất cả.

### Lệnh trong lúc chat (`/...`)

`/help` `/new` `/save` `/load` `/sessions` `/clear` `/model` `/models`
`/mode build|plan|ask` (build = sửa được file, plan = chỉ lập kế hoạch, ask = hỏi đáp thuần)
`/add <tệp>` `/files` `/context` `/ls` `/cat` `/grep` `/shell` `/diff` `/apply` `/undo`
`/init` `/review` `/compact` `/stats` `/cost` `/retry` `/export` `/doctor` `/exit`

## Cấu hình

File cấu hình: `~/.aiplus/config.json` (tạo tự động lần đầu chạy). Mặc định đúng tham số của
Space: model `CDG-1.5`, temperature `0.7`, top_p `0.95`, repetition_penalty `1.1`, `show_stats = False`.

Ghi đè nhanh bằng biến môi trường: `AIPLUS_MODEL`, `AIPLUS_TEMPERATURE`, `AIPLUS_TOP_P`,
`AIPLUS_REP`, `AIPLUS_LANG`, `AIPLUS_TIMEOUT`, `AIPLUS_SPACE`, `AIPLUS_HF_TOKEN`, `AIPLUS_HOME`.
Xem mẫu ở [`.env.example`](.env.example).

Test offline không gọi mạng: đặt `AIPLUS_MOCK=1` rồi chạy `aiplus run "xin chào"`.

## Cho người phát triển

```powershell
git clone https://github.com/lamgameproz-sketch/aiplus-cli.git
cd aiplus-cli
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest
aiplus --help
```

### Đăng repo này lên GitHub của bạn

```powershell
cd aiplus-cli
gh auth login                                   # đăng nhập GitHub 1 lần
gh repo create aiplus-cli --public --source=. --push
```

Repo đã gắn sẵn username `lamgameproz-sketch` trong README, `pyproject.toml` và script cài đặt,
nên mọi lệnh tải ở trên dùng được ngay sau khi push.

## Cấu trúc thư mục

```
aiplus-cli/
├── pyproject.toml       # đóng gói + lệnh `aiplus`
├── install.ps1 / install.sh
└── aiplus/
    ├── cli.py           # điểm vào dòng lệnh
    ├── backend.py       # gọi Space lamgamepro1/CodeGo bằng gradio_client (/chat, /list_models)
    ├── chat.py          # chat tương tác trong terminal
    ├── agent.py         # agent nhiều bước
    ├── tools.py         # list/read/write/grep/shell
    ├── patch.py         # tách khối code, diff, backup, undo
    ├── config.py        # cấu hình ~/.aiplus/config.json
    ├── context.py       # ngữ cảnh dự án gửi kèm AI
    ├── session.py       # phiên làm việc
    ├── ui.py            # giao diện terminal (Rich nếu có)
    └── ...
```

## Giấy phép

MIT — xem [LICENSE](LICENSE).
