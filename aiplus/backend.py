"""Lớp gọi AI qua Hugging Face Space `lamgamepro1/CodeGo` bằng gradio_client.

Hợp đồng API bắt buộc (đúng đoạn Python gốc, không bịa endpoint khác):

    from gradio_client import Client
    client = Client("lamgamepro1/CodeGo")  # Space private: Client("...", token="hf_xxx")
    print(client.predict(api_name="/list_models")["models"])
    reply = client.predict(
        {"text": "...", "files": []},
        "CDG-1.5", "",        # model, yêu cầu bổ sung (custom_prompt)
        0.7, 0.95, 1.1,      # temperature, top_p, repeat_penalty
        False,               # show_stats: tắt dòng thống kê
        api_name="/chat",
    )
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from aiplus import config as config_mod
from aiplus.util import call_with_timeout, cache_dir

SPACE = "lamgamepro1/CodeGo"
DEFAULT_MODEL = "CDG-1.5"
MODELS_CACHE_TTL = 3600  # 1 giờ


class BackendError(RuntimeError):
    """Lỗi khi gọi Space, kèm thông điệp tiếng Việt sẵn sàng in ra màn hình."""

    def __init__(self, user_message: str, original: BaseException | None = None) -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.original = original


def map_exception(exc: BaseException) -> str:
    """Dịch lỗi thô của gradio_client/mạng thành hướng dẫn tiếng Việt có thể hành động."""
    text = f"{type(exc).__name__}: {exc}".lower()
    if isinstance(exc, TimeoutError) or "timeout" in text or "timed out" in text:
        return ("Space đang phản hồi chậm (có thể đang khởi động lại sau khi ngủ, "
                "lần đầu có thể mất 1–2 phút). Vui lòng thử lại sau ít phút. "
                "Chạy `aiplus doctor` để chẩn đoán.")
    if any(k in text for k in ("401", "403", "unauthorized", "forbidden", "private")):
        return ("Space này là private hoặc token không hợp lệ. "
                "Chạy: aiplus auth hf_xxxxxxxx  (hoặc đặt biến môi trường AIPLUS_HF_TOKEN).")
    if any(k in text for k in ("queue", "busy", "full", "too many")):
        return "Space đang bận (hàng đợi đầy). Đang thử lại…"
    if any(k in text for k in ("sleeping", "starting", "loading", "runtime", "503", "502")):
        return "Space đang khởi động lại, chờ 10–30 giây rồi thử tiếp."
    if any(k in text for k in ("model", "not found", "invalid choice", "invalid")):
        return "Model không hợp lệ hoặc không tồn tại trên Space. Xem danh sách: aiplus models"
    if any(k in text for k in ("connection", "connect", "network", "ssl", "name resolution", "dns")):
        return ("Không kết nối được Hugging Face. Kiểm tra mạng/VPN/proxy rồi thử lại. "
                "Chạy `aiplus doctor` để chẩn đoán.")
    if "gradio_client" in text and ("no module" in text or "not installed" in text):
        return "Chưa cài gradio_client. Chạy: pip install gradio_client"
    return f"Lỗi không xác định khi gọi Space: {type(exc).__name__}: {exc}"


def normalize_models(result: Any) -> list[str]:
    """Chuẩn hoá kết quả /list_models (dict có khoá 'models', list thuần, hoặc tuple)."""
    candidates: Any = result
    if isinstance(result, (list, tuple)) and result and isinstance(result[0], dict):
        candidates = result[0]
    if isinstance(candidates, dict):
        candidates = candidates.get("models") or []
    if not isinstance(candidates, (list, tuple)):
        return []
    out: list[str] = []
    for item in candidates:
        if isinstance(item, dict):
            label = item.get("id") or item.get("name") or item.get("label") or item.get("model")
            if label:
                out.append(str(label))
        elif item is not None and str(item).strip():
            out.append(str(item))
    return out


_THINK_BLOCK_RE = re.compile(
    r"<(think|thinking|thought|throw|reasoning|scratchpad|analysis|reflection|internal)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_THINK_TAG_RE = re.compile(
    r"</?(?:think|thinking|thought|throw|reasoning|scratchpad|analysis|reflection|internal)\b[^>]*>",
    re.IGNORECASE,
)

# Thẻ HTML đời thường được phép xuất hiện trong câu trả lời; thẻ lạ ngoài danh sách này
# (kiểu <themargin>, <thought>...) là dấu hiệu model sinh rác định dạng.
_HTML_OK_TAGS = {
    "a", "b", "blockquote", "br", "code", "dd", "details", "div", "dl", "dt", "em",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "ol", "p", "pre",
    "small", "span", "strong", "sub", "summary", "sup", "table", "tbody", "td",
    "tfoot", "th", "thead", "tr", "u", "ul",
}


def reply_looks_junk(reply: str, request_text: str) -> bool:
    """Đoán câu trả lời bị lỗi định dạng/lạc đề để gọi lại 1 lần có nhắc nhở mạnh hơn.

    Junk = chứa thẻ XML lạ ngoài khối mã, hoặc câu hỏi thường mà trả mã nguồn /
    mở đầu phân tích kiến trúc dài (đúng kiểu lỗi model hay gặp với các câu như
    "xin chào", "1+1=?").
    """
    outside_code = re.sub(r"```.*?```", "", str(reply), flags=re.DOTALL)
    # Moi khoi <...> la (ke ca the tieng Viet co dau/khoang trang kieu "<thuôc cài đặt>")
    # ma token dau tien khong thuoc HTML thuong dung deu tinh la dinh dang rac.
    for inner in re.findall(r"<([^<>\n]{1,60})>", outside_code):
        token = re.split(r"[\s/>]+", inner.strip().lstrip("/"))[0].strip().lower()
        token = token.strip(".,:;!?\"'")
        if token and not token[0].isdigit() and token not in _HTML_OK_TAGS:
            return True
    # Câu chào hỏi mà câu trả lời không có dấu hiệu chào/giúp đỡ nào -> model nói nhảm
    # (mẫu thật đã gặp: hỏi "xin chào" -> "bó bó, đừng chướng bụng.").
    req_low = str(request_text).lower()
    _GREET_REQ = (
        "xin chào", "chào bạn", "chào mừng", "hello", "hey", "alo",
        "good morning", "good afternoon", "good evening",
    )
    if any(g in req_low for g in _GREET_REQ) or req_low.strip() in {"hi", "hi!", "hi.", "chào"}:
        rep_low = str(reply).lower()
        _GREET_OK_WORDS = (
            "chào", "giúp", "aiplus", "codego", "assist", "how can i",
            "rất vui", "vui được gặp", "kính chào",
        )
        if not any(w in rep_low for w in _GREET_OK_WORDS) and not re.search(
            r"\b(hi|hello|hey|alo)\b", rep_low
        ):
            return True
    try:
        from aiplus.context import is_simple_question
    except Exception:  # noqa: BLE001
        return False
    if is_simple_question(str(request_text)):
        if "```" in str(reply):
            return True
        low = str(reply).lower()
        if "kiến trúc" in low or "mã nguồn chuẩn xác" in low:
            return True
        # Nhại lại system prompt thay vì trả lời (mẫu thật: chào -> "Bạn là AIPlus CLI, trợ lý...").
        first = low.lstrip()
        if first.startswith("bạn là") or first.startswith("you are"):
            return True
    return False


def clean_reply(text: str) -> str:
    """Bỏ phần thừa model tự xuất ra trước câu trả lời thật.

    Model hay bọc suy luận nội bộ trong <think>...</think> (hoặc biến thể <throw>...)
    rồi CLI in nguyên ra màn hình; hàm này gỡ hết các khối đó + mọi thẻ sót lại, gộp
    dòng trống thừa và cắt khoảng trắng/dấu câu lạc đầu câu. Nội dung mã nguồn giữ
    nguyên (chỉ gộp tối đa 2 dòng trống liên tiếp).
    """
    cleaned = _THINK_BLOCK_RE.sub("", str(text))
    cleaned = _THINK_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = cleaned.strip()
    if cleaned.startswith(","):  # model hay sót dấu phẩy lạc đầu câu chào
        cleaned = cleaned[1:].lstrip()
    return cleaned.strip()


def normalize_reply(result: Any) -> str:
    """Chuẩn hoá kết quả /chat (str | dict | list/tuple) thành một chuỗi sạch."""
    if result is None:
        return ""
    if isinstance(result, str):
        return clean_reply(result)
    if isinstance(result, dict):
        for key in ("text", "response", "content", "message", "output", "reply", "value"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return clean_reply(value)
        return json.dumps(result, ensure_ascii=False)
    if isinstance(result, (list, tuple)):
        parts = [normalize_reply(item) for item in result]
        return clean_reply("\n".join(part for part in parts if part))
    return clean_reply(str(result))


def _is_mock() -> bool:
    return os.environ.get("AIPLUS_MOCK", "").strip().lower() in {"1", "true", "yes", "on"}


def _mock_reply(text: str, model: str) -> str:
    low = text.lower()
    first = " ".join(text.split())[:120]
    if "debounce" in low:
        return (
            "[AIPLUS_MOCK] Đây là câu trả lời giả lập cho test offline (không gọi mạng).\n\n"
            "```ts path=src/debounce.ts\n"
            "export function debounce<A extends unknown[]>(fn: (...a: A) => void, ms = 300) {\n"
            "  let t: ReturnType<typeof setTimeout> | undefined;\n"
            "  return (...args: A) => {\n"
            "    clearTimeout(t);\n"
            "    t = setTimeout(() => fn(...args), ms);\n"
            "  };\n"
            "}\n"
            "```\n"
        )
    return (
        f"[AIPLUS_MOCK] (model={model}) Tôi đã nhận yêu cầu: {first}\n\n"
        "Đây là phản hồi giả lập để chạy test mà không cần mạng/token. "
        "Bỏ AIPLUS_MOCK để gọi Space thật."
    )


class AIPlusBackend:
    """Backend AI: singleton client (tạo lười), cache model, retry + timeout, mock cho test."""

    def __init__(
        self,
        cfg: dict[str, Any] | None = None,
        token: str | None = None,
        client_factory: Callable[[str, str | None], Any] | None = None,
        mock: bool | None = None,
    ) -> None:
        self.cfg: dict[str, Any] = dict(cfg) if cfg is not None else config_mod.resolved()
        self.space: str = str(self.cfg.get("space") or SPACE)
        self.token: str | None = token if token is not None else (config_mod.get_token() or None)
        self.mock: bool = _is_mock() if mock is None else mock
        self._client_factory = client_factory
        self._client: Any = None
        self._lock = threading.Lock()

    # -- client --------------------------------------------------------- #
    def _make_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory(self.space, self.token)
        try:
            from gradio_client import Client
        except ImportError as exc:
            raise BackendError(map_exception(exc), exc) from exc
        # Đúng đoạn gốc: Space private thì Client("...", token="hf_xxx")
        if self.token:
            return Client(self.space, token=self.token)
        return Client(self.space)

    def client(self) -> Any:
        if self._client is None:
            with self._lock:
                if self._client is None:
                    self._client = self._make_client()
        return self._client

    # -- cache model ---------------------------------------------------- #
    def _cache_path(self) -> Path:
        return cache_dir() / "models.json"

    def _read_cache(self) -> list[str]:
        try:
            data = json.loads(self._cache_path().read_text(encoding="utf-8"))
            if data.get("space") == self.space and isinstance(data.get("models"), list):
                return [str(m) for m in data["models"]]
        except Exception:
            pass
        return []

    def _cache_fresh(self) -> bool:
        try:
            data = json.loads(self._cache_path().read_text(encoding="utf-8"))
            return (time.time() - float(data.get("ts", 0))) < MODELS_CACHE_TTL
        except Exception:
            return False

    def _write_cache(self, models: list[str]) -> None:
        try:
            payload = {"space": self.space, "ts": time.time(), "models": models}
            path = self._cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    # -- gọi mạng có timeout + retry ------------------------------------ #
    def _call(self, fn: Callable[[Any], Any], timeout: float | None = None) -> Any:
        timeout = float(timeout or self.cfg.get("request_timeout") or 180)
        retries = max(1, int(self.cfg.get("retries") or 1))
        delays = [2.0, 5.0, 10.0, 15.0]
        last_exc: BaseException | None = None
        for attempt in range(retries):
            try:
                return call_with_timeout(lambda: fn(self.client()), timeout)
            except BackendError:
                raise
            except BaseException as exc:  # noqa: BLE001 - map sang thông điệp tiếng Việt
                last_exc = exc
                message = map_exception(exc)
                # Lỗi xác thực/model thì retry vô ích.
                text = f"{type(exc).__name__}: {exc}".lower()
                if any(k in text for k in ("401", "403", "unauthorized", "forbidden", "private")):
                    raise BackendError(message, exc) from exc
                if attempt + 1 >= retries:
                    raise BackendError(message, exc) from exc
                time.sleep(delays[min(attempt, len(delays) - 1)])
        raise BackendError(map_exception(last_exc or RuntimeError("không rõ")), last_exc)  # pragma: no cover

    # -- API công khai --------------------------------------------------- #
    def list_models(self, force: bool = False) -> list[str]:
        """GET danh sách model. Đúng dòng gốc: client.predict(api_name="/list_models")["models"]."""
        if self.mock:
            return [str(self.cfg.get("model") or DEFAULT_MODEL)]
        if not force and self._cache_fresh():
            cached = self._read_cache()
            if cached:
                return cached
        try:
            # ĐÚNG thứ tự/gọi như đoạn Python gốc của chủ Space:
            result = self._call(lambda c: c.predict(api_name="/list_models"))
        except BackendError:
            cached = self._read_cache()
            if cached:
                return cached
            raise
        models = normalize_models(result)
        if models:
            self._write_cache(models)
        return models

    def chat(
        self,
        text: str,
        files: Iterable[str | Path] = (),
        model: str | None = None,
        extra: str = "",
        temperature: float | None = None,
        top_p: float | None = None,
        repetition_penalty: float | None = None,
        show_stats: bool | None = None,
    ) -> str:
        """Gửi 1 lượt chat. `extra` chính là tham số thứ 3 (custom_prompt / yêu cầu bổ sung)."""
        model = model or str(self.cfg.get("model") or DEFAULT_MODEL)
        temperature = float(self.cfg.get("temperature", 0.7) if temperature is None else temperature)
        top_p = float(self.cfg.get("top_p", 0.95) if top_p is None else top_p)
        repetition_penalty = float(
            self.cfg.get("repetition_penalty", 1.1) if repetition_penalty is None else repetition_penalty
        )
        show_stats = bool(self.cfg.get("show_stats", False) if show_stats is None else show_stats)

        if self.mock:
            return _mock_reply(text, model)

        handles: list[Any] = []
        try:
            from gradio_client import handle_file
        except Exception:  # noqa: BLE001 - gradio_client cũ: dùng đường dẫn chuỗi
            handle_file = None  # type: ignore[assignment]
        for f in files or ():
            p = str(f)
            try:
                handles.append(handle_file(p) if handle_file else p)
            except Exception:  # noqa: BLE001
                handles.append(p)

        value = {"text": text, "files": handles}

        def _predict(client: Any) -> Any:
            # ĐÚNG payload + thứ tự tham số như lệnh gốc (không được đổi thứ tự):
            # {"text","files"}, model, custom_prompt, temperature, top_p, repeat_penalty, show_stats
            return client.predict(
                value,
                model,
                extra,
                temperature,
                top_p,
                repetition_penalty,
                show_stats,
                api_name="/chat",
            )

        reply = normalize_reply(self._call(_predict))
        if not reply.strip():
            raise BackendError(
                "Space trả về câu trả lời rỗng. Space có thể chưa nạp xong model — "
                "hãy chờ ít phút rồi thử lại, hoặc đổi model bằng: aiplus models")
        if reply_looks_junk(reply, text):
            # Model sinh rác (thẻ lạ/lạc đề/viết code cho câu thường): gọi lại đúng 1 lần
            # với nhắc nhở mạnh hơn thay vì in thẳng ra màn hình. Lượt 2 mà vẫn rác thì
            # giữ lượt 1 (đã lọc think/throw) để không thay bằng một lượt rác khác.
            reinforced = (
                str(extra or "")
                + "\n\n[LƯU Ý QUAN TRỌNG] Câu trả lời trước bị lỗi định dạng hoặc lạc đề. "
                "Trả lời lại TRỰC TIẾP câu hỏi của người dùng bằng văn bản thường, ngắn gọn: "
                "không thẻ XML, không phân tích kiến trúc, không viết mã nguồn trừ khi "
                "người dùng trực tiếp yêu cầu mã."
            ).strip()

            # Lượt gọi lại dùng temperature thấp (<= 0.2) cho bớt ngẫu hứng sinh rác,
            # các tham số còn lại giữ nguyên đúng lệnh gốc.
            retry_temperature = min(float(temperature), 0.2)

            def _predict_retry(client: Any) -> Any:
                return client.predict(
                    value, model, reinforced, retry_temperature, top_p,
                    repetition_penalty, show_stats, api_name="/chat",
                )

            try:
                reply_retry = normalize_reply(self._call(_predict_retry))
            except BackendError:
                reply_retry = ""
            if reply_retry.strip() and not reply_looks_junk(reply_retry, text):
                reply = reply_retry
        return reply


# --------------------------------------------------------------------------- #
# Hàm tiện ích dùng thẳng đoạn gốc (cho import ngoài / script nhỏ)
# --------------------------------------------------------------------------- #
def list_space_models(token: str | None = None, space: str = SPACE) -> list[str]:
    """Đúng đoạn gốc:

        from gradio_client import Client
        client = Client("lamgamepro1/CodeGo")
        print(client.predict(api_name="/list_models")["models"])
    """
    from gradio_client import Client

    client = Client(space, token=token) if token else Client(space)
    result = client.predict(api_name="/list_models")
    return normalize_models(result)


def chat_via_space(
    text: str,
    model: str = DEFAULT_MODEL,
    custom_prompt: str = "",
    temperature: float = 0.7,
    top_p: float = 0.95,
    repeat_penalty: float = 1.1,
    show_stats: bool = False,
    files: Iterable[str | Path] = (),
    token: str | None = None,
    space: str = SPACE,
) -> str:
    """Gửi đúng một câu hỏi như đoạn gốc `client.predict(..., api_name="/chat")`."""
    from gradio_client import Client

    client = Client(space, token=token) if token else Client(space)
    reply = client.predict(
        {"text": text, "files": [str(f) for f in files]},
        model,
        custom_prompt,
        temperature,
        top_p,
        repeat_penalty,
        show_stats,
        api_name="/chat",
    )
    return normalize_reply(reply)
