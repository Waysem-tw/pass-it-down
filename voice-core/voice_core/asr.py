"""轉錄後端。內建 LocalWhisper（faster-whisper，本機）與 OpenAITranscriber（OpenAI 相容 /audio/transcriptions）。

模型選擇依據（實測，CPU、int8、25 秒合成語音、帶術語提示）：
  small            轉錄 8.3 s、記憶體 +0.39 GB、錯 1 處
  large-v3-turbo   轉錄 14.9 s、記憶體 +0.82 GB、錯 2 處
→ 預設 small。合成語音乾淨；現場有機台噪音與口音，實際準確度以實機錄音為準。台語辨識差。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Protocol, Sequence, runtime_checkable

import httpx

from .net import open_client
from .results import Segment

# 半形標點換全形：Whisper 中文輸出常給半形逗號，畫面上會像機器產物
_PUNCT = str.maketrans({",": "，", "?": "？", "!": "！", ":": "：", ";": "；"})


DEFAULT_INTRO = "以下是口述內容"


def _check_intro(intro: str | None) -> str:
    if intro is None:
        return DEFAULT_INTRO
    if not isinstance(intro, str) or not intro.strip():
        raise ValueError("轉錄後端：intro 必須是非空字串，例如「以下是機台現場師傅的口述」")
    return intro.strip().rstrip("，。,.")


def glossary_prompt(glossary: Sequence[str], intro: str = DEFAULT_INTRO) -> str:
    """術語提示：Whisper 會被提示文字的用字與繁簡帶著走，所以一律用繁體開頭，再列術語。

    開頭措辭會影響轉錄（實測：同一段錄音，「以下是機台現場師傅的口述」把「試切」轉對，
    「以下是口述內容」轉成「是切」；證據僅 1 段合成語音）。所以開頭可由後端設定 intro 指定。
    """
    words = "、".join(w.strip() for w in glossary if w and w.strip())
    return f"{intro}，繁體中文。用語：{words}。" if words else f"{intro}，繁體中文。"


def to_fullwidth(text: str) -> str:
    return text.translate(_PUNCT)


@runtime_checkable
class Transcriber(Protocol):
    """擴充點：自訂轉錄後端。回傳逐字稿純文字，失敗丟例外（VoiceHelper 負責轉成狀態）。"""

    name: str

    def transcribe(self, path: str, glossary: Sequence[str]) -> str: ...


@runtime_checkable
class TimedTranscriber(Protocol):
    """選用擴充點：同時回逐字稿與分段時間。後端有這個方法，VoiceHelper 就改用它；
    只實作 transcribe() 的自訂後端照常可用，只是逐字稿沒有分段、欄位沒有播放區間。

    回傳 (text, segments)：各段 text 依序串起來、去頭尾空白必須等於 text，否則分段會被丟棄。
    """

    name: str

    def transcribe_timed(self, path: str, glossary: Sequence[str]) -> tuple[str, tuple[Segment, ...]]: ...


# ---- LocalWhisper：模型以（名稱, 裝置, 精度）為鍵，全行程共用一份 ----

_MODELS: dict[tuple[str, str, str], Any] = {}
_MODELS_LOCK = threading.Lock()


class LocalWhisper:
    """本機 faster-whisper。

    - 模型以（名稱, 裝置, 精度）為鍵全行程共用一份：建幾個 LocalWhisper 都不會重複載入、記憶體不加倍
    - 一律離線載入（local_files_only）：模型須事先下載；使用當下不連網，
      下載失敗時才報錯會讓使用者等很久
    - model 可為模型名稱（"small"）或本機模型資料夾路徑
    - intro：術語提示的開頭（預設「以下是口述內容」），見 glossary_prompt
    - 不負責排隊：同時呼叫 transcribe 的序列化由 VoiceHelper 的單一工作執行緒保證
    """

    def __init__(self, model: str = "small", device: str = "cpu", compute_type: str = "int8",
                 intro: str | None = None) -> None:
        if not isinstance(model, str) or not model.strip():
            raise ValueError("LocalWhisper：model 必須是模型名稱或資料夾路徑")
        self.model = model.strip()
        self.device = device
        self.compute_type = compute_type
        self.intro = _check_intro(intro)
        self.name = f"local:{self.model}"
        self.load_seconds: float | None = None  # 這個實例觸發載入時的耗時；共用到既有模型時為 0

    def _key(self) -> tuple[str, str, str]:
        return (self.model, self.device, self.compute_type)

    @property
    def loaded(self) -> bool:
        return self._key() in _MODELS

    def load(self) -> Any:
        key = self._key()
        with _MODELS_LOCK:
            if key not in _MODELS:
                from faster_whisper import WhisperModel  # 選裝相依（pip install voice-core[local]）

                t = time.perf_counter()
                _MODELS[key] = WhisperModel(
                    self.model, device=self.device, compute_type=self.compute_type, local_files_only=True
                )
                self.load_seconds = time.perf_counter() - t
            elif self.load_seconds is None:
                self.load_seconds = 0.0
            return _MODELS[key]

    def release(self) -> None:
        """從共用快取移除這個模型，讓記憶體可以回收；之後再用會重新載入。

        VoiceHelper 換成別的轉錄後端時呼叫（排在佇列最後，舊工作先跑完）。
        """
        with _MODELS_LOCK:
            model = _MODELS.pop(self._key(), None)
        if model is not None:
            del model
            import gc

            gc.collect()

    def warm_up(self) -> None:
        """載入模型並空跑 1 秒靜音，讓第一段實錄不必付冷啟動與首次推論的時間。

        實測：外接碟冷啟動時第一段 5.6 秒錄音要 78.5 s 才出逐字稿；熱的時候載入 8.8 s、轉錄 2.5–5.6 s。
        """
        import numpy as np

        model = self.load()
        # 不開 VAD：靜音會被 VAD 整段濾掉，編碼器就沒有真的跑
        list(model.transcribe(np.zeros(16000, dtype=np.float32), language="zh", vad_filter=False, beam_size=1)[0])

    def transcribe(self, path: str, glossary: Sequence[str]) -> str:
        return self.transcribe_timed(path, glossary)[0]

    def transcribe_timed(self, path: str, glossary: Sequence[str]) -> tuple[str, tuple[Segment, ...]]:
        """TimedTranscriber：保留 faster-whisper 的分段時間。

        逐段轉全形再串：to_fullwidth 是逐字一對一替換、不動空白，結果與「先串再轉、去頭尾空白」完全相同。
        """
        model = self.load()
        raw, _info = model.transcribe(
            str(path), language="zh", initial_prompt=glossary_prompt(glossary, self.intro), vad_filter=True, beam_size=5,
            word_timestamps=True,
        )
        segments = tuple(clause for s in raw for clause in _split_clauses(s))
        return "".join(s.text for s in segments).strip(), segments


_CLAUSE_END = set("，。、！？；：,.!?;:")


def _split_clauses(seg: Any) -> list[Segment]:
    """把 faster-whisper 的一段在標點處切成短句，時間取該短句第一個字的開始到最後一個字的結束（逐字時間）。

    真人一口氣講下去時，Whisper 常整個 30 秒處理窗只給一段，三欄原句都從同一處播；
    開 word_timestamps 實測轉錄只慢約 2%（37 秒錄音 10.65→10.89 s）、逐字稿不變。
    沒有逐字資料，或逐字串起來和該段文字對不上時，退回整段（維持「各段串起來＝逐字稿」的不變量）。
    """
    def sec(t: Any) -> float:  # faster-whisper 的逐字時間是 numpy 浮點數：轉成一般 float 再存
        return round(float(t), 2)

    whole = [Segment(sec(seg.start), sec(seg.end), to_fullwidth(seg.text))]
    words = getattr(seg, "words", None) or ()
    if not words or to_fullwidth("".join(w.word for w in words)) != whole[0].text:
        return whole
    out: list[Segment] = []
    buf: list[Any] = []
    for w in words:
        buf.append(w)
        if w.word.strip() and w.word.strip()[-1] in _CLAUSE_END:
            out.append(Segment(sec(buf[0].start), sec(buf[-1].end), to_fullwidth("".join(x.word for x in buf))))
            buf = []
    if buf:
        out.append(Segment(sec(buf[0].start), sec(buf[-1].end), to_fullwidth("".join(x.word for x in buf))))
    return out


# ---- OpenAITranscriber ----

class OpenAITranscriber:
    """OpenAI 相容轉錄服務（POST {base_url}/audio/transcriptions，httpx 直呼 REST）。

    base_url 照 OpenAI 慣例含版本路徑，例如 "http://localhost:8000/v1"。
    錯誤訊息不含金鑰（金鑰只放在 Authorization 標頭，例外與訊息都不帶標頭）。
    """

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        model: str = "whisper-1",
        timeout: float = 120.0,
        transport: httpx.BaseTransport | None = None,  # 測試用：注入 httpx.MockTransport
        intro: str | None = None,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip().startswith(("http://", "https://")):
            raise ValueError("OpenAITranscriber：base_url 必須以 http:// 或 https:// 開頭")
        self.intro = _check_intro(intro)
        self.base_url = base_url.strip().rstrip("/")
        self._api_key = api_key or None
        self.model = model
        self.timeout = timeout
        self._transport = transport
        self.name = f"openai:{self.base_url}"

    def __repr__(self) -> str:  # 不印金鑰
        return f"OpenAITranscriber(base_url={self.base_url!r}, model={self.model!r})"

    def transcribe(self, path: str, glossary: Sequence[str]) -> str:
        p = Path(path)
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        data = {"model": self.model, "language": "zh", "prompt": glossary_prompt(glossary, self.intro),
                "response_format": "json"}
        try:
            with open_client(self.base_url, self.timeout, self._transport) as client, p.open("rb") as fh:
                resp = client.post(
                    f"{self.base_url}/audio/transcriptions",
                    headers=headers,
                    data=data,
                    files={"file": (p.name, fh, "application/octet-stream")},
                )
        except httpx.HTTPError as error:
            raise RuntimeError(f"轉錄服務連線失敗（{self.base_url}）：{type(error).__name__}") from None
        if resp.status_code != 200:
            raise RuntimeError(f"轉錄服務回應 HTTP {resp.status_code}：{resp.text[:200]}")
        try:
            text = resp.json()["text"]
        except (ValueError, KeyError, TypeError):
            raise RuntimeError(f"轉錄服務回應格式不符（缺 text）：{resp.text[:200]}") from None
        return to_fullwidth(str(text).strip())
