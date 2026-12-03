"""VoiceHelper：後端解析、單一工作執行緒佇列、狀態、重新設定。

一個行程建一個 VoiceHelper（文件約定，不做全域單例）。後端失敗不丟例外，寫進 CaseResult.status 與 error；
只有設定錯誤（例如模板沒有欄位、找不到金鑰）在建構或 reconfigure 時丟 ValueError。
呼叫端只需要這一個物件，不必自己串轉錄、佇列與整理。

佇列：轉錄與整理都在同一條單一工作執行緒依序做。process()／transcribe() 也經過這條佇列，
所以不論從幾個執行緒同時呼叫，模型都不會同時跑兩段。
設定快照：submit() 當下就抓住當時的設定，之後 reconfigure() 不影響已排隊的工作。
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .asr import LocalWhisper, OpenAITranscriber, TimedTranscriber, Transcriber
from .extract import _locate_spans, build_prompt, parse_json, verify_quotes
from .llm import LLM, GeminiLLM, OpenAICompatLLM
from .results import CaseResult, Transcript, TranscribeError
from .templates import MAINTENANCE_4, Template


TRANSCRIBE_ONLY = "未整理：這筆只轉錄"  # submit(audio, extract=False) 的 error（0.3.0）


def _mask(spec: Any) -> Any:
    if isinstance(spec, dict):
        return {k: ("***" if k == "api_key" and v else _mask(v)) for k, v in spec.items()}
    return spec


@dataclass(frozen=True)
class Config:
    """設定。asr／llm 可為字串、dict 或自訂物件（符合 Transcriber／LLM Protocol）。

    asr：
      "local:small"（預設）、"local:<模型名或資料夾路徑>"
      {"type": "local", "model": "small", "device": "cpu", "compute_type": "int8", "intro": "以下是機台現場師傅的口述"}
      {"type": "openai", "base_url": "http://localhost:8000/v1", "model": "whisper-1", "api_key": "…" 或 "api_key_env": "…", "intro": "…"}
      intro＝術語提示開頭，可省略（預設「以下是口述內容」）；措辭會影響轉錄，見 asr.glossary_prompt
    llm（None＝只轉錄，extract_skipped；不設預設整理後端）：
      {"type": "gemini", "model": "gemini-2.5-pro", "api_key": "…" 或 "api_key_env": "GEMINI_API_KEY"}
      {"type": "openai", "base_url": "http://localhost:11434/v1", "model": "…", "api_key"／"api_key_env" 可省略}

    api_key 是執行期由呼叫端（例如從 Windows 認證管理員）帶入的值，repr 時遮掉；要存檔的設定用 api_key_env。
    """

    asr: str | dict | Transcriber = "local:small"
    llm: dict | LLM | None = None
    template: Template = MAINTENANCE_4
    timeout: float = 60.0

    def __repr__(self) -> str:
        return (f"Config(asr={_mask(self.asr)!r}, llm={_mask(self.llm)!r}, "
                f"template={self.template.name!r}, timeout={self.timeout!r})")

    @classmethod
    def from_dict(cls, d: dict) -> Config:
        """設定頁 JSON → Config。template 為模板 JSON（省略＝MAINTENANCE_4）。格式錯丟 ValueError。"""
        if not isinstance(d, dict):
            raise ValueError("設定：必須是 JSON 物件")
        unknown = sorted(set(d) - {"asr", "llm", "template", "timeout"})
        if unknown:
            raise ValueError(f"設定：不認得的欄位 {unknown[0]}（可用：asr、llm、template、timeout）")
        template = Template.from_dict(d["template"]) if d.get("template") is not None else MAINTENANCE_4
        timeout = d.get("timeout", 60.0)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("設定：timeout 必須是正數（秒）")
        config = cls(asr=d.get("asr", "local:small"), llm=d.get("llm"), template=template, timeout=float(timeout))
        _resolve_asr(config.asr)  # 格式錯就在這裡丟，不等到建 VoiceHelper
        _resolve_llm(config.llm)
        return config


# ---- 後端解析：設定錯誤一律 ValueError ----

def _key(spec: dict, who: str, required: bool) -> str | None:
    if spec.get("api_key"):
        return str(spec["api_key"])
    env = spec.get("api_key_env")
    if env:
        value = os.environ.get(str(env), "")
        if value:
            return value
        if required:
            raise ValueError(f"{who}：環境變數 {env} 沒有設定金鑰")
        return None
    if required:
        raise ValueError(f"{who}：缺少金鑰（api_key 或 api_key_env）")
    return None


def _resolve_asr(spec: str | dict | Transcriber) -> Transcriber:
    if isinstance(spec, str):
        kind, _, model = spec.partition(":")
        if kind != "local":
            raise ValueError(f"轉錄後端：不認得「{spec}」，字串只支援 local:<模型>；其他後端用 dict 設定")
        return LocalWhisper(model or "small")
    if isinstance(spec, dict):
        kind = spec.get("type")
        if kind == "local":
            return LocalWhisper(spec.get("model", "small"), spec.get("device", "cpu"), spec.get("compute_type", "int8"),
                                intro=spec.get("intro"))
        if kind == "openai":
            if not spec.get("base_url"):
                raise ValueError("轉錄後端 openai：缺少 base_url")
            return OpenAITranscriber(spec["base_url"], _key(spec, "轉錄後端 openai", required=False),
                                     spec.get("model", "whisper-1"), intro=spec.get("intro"))
        raise ValueError(f"轉錄後端：不認得 type「{kind}」（可用：local、openai）")
    if isinstance(spec, Transcriber):
        return spec
    raise ValueError("轉錄後端：必須是字串、dict，或有 name 與 transcribe(path, glossary) 的物件")


def _resolve_llm(spec: dict | LLM | None) -> LLM | None:
    if spec is None:
        return None
    if isinstance(spec, dict):
        kind = spec.get("type")
        if kind == "gemini":
            return GeminiLLM(spec.get("model", "gemini-2.5-pro"), _key(spec, "整理後端 gemini", required=True))
        if kind == "openai":
            if not spec.get("base_url") or not spec.get("model"):
                raise ValueError("整理後端 openai：缺少 base_url 或 model")
            return OpenAICompatLLM(spec["base_url"], spec["model"], _key(spec, "整理後端 openai", required=False))
        raise ValueError(f"整理後端：不認得 type「{kind}」（可用：gemini、openai）")
    if isinstance(spec, LLM):
        return spec
    raise ValueError("整理後端：必須是 None、dict，或有 name 與 complete(prompt, timeout) 的物件")


@dataclass(frozen=True)
class _Snapshot:
    config: Config
    asr: Transcriber
    llm: LLM | None


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _short(error: BaseException) -> str:
    return f"{type(error).__name__}: {str(error)[:200]}"


class VoiceHelper:
    """轉錄＋整理的深物件。一個行程建一個；用完呼叫 close()（系統匣「結束」時）。"""

    def __init__(self, config: Config) -> None:
        self._snap = self._build(config)  # 設定錯誤在這裡丟 ValueError
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice-core")
        self._pending = 0
        self._asr_state = "未載入"
        self._closed = False

    @staticmethod
    def _build(config: Config) -> _Snapshot:
        if not isinstance(config, Config):
            raise ValueError("VoiceHelper：config 必須是 Config")
        return _Snapshot(config, _resolve_asr(config.asr), _resolve_llm(config.llm))

    # ---- 佇列 ----

    def _enqueue(self, fn, *args) -> Future:
        with self._lock:
            if self._closed:
                raise RuntimeError("VoiceHelper 已關閉")
            self._pending += 1
        future = self._executor.submit(fn, *args)
        future.add_done_callback(self._done)
        return future

    def _done(self, _future: Future) -> None:
        with self._lock:
            self._pending -= 1

    # ---- 預熱 ----

    def warm_up(self) -> None:
        """排入背景預熱（不阻塞）：載入模型並空跑一次。失敗只寫狀態，錄音進來時再載入。後端沒有 warm_up 就略過。"""
        snap = self._snap
        if not hasattr(snap.asr, "warm_up"):
            return
        with self._lock:
            self._asr_state = "預熱中"

        def run() -> None:
            t = time.perf_counter()
            try:
                snap.asr.warm_up()  # type: ignore[attr-defined]
                state = f"已載入（{time.perf_counter() - t:.1f} s）"
            except Exception as error:
                state = f"預熱失敗：{type(error).__name__}（錄音進來時再載入）"
            with self._lock:
                if self._snap.asr is snap.asr:  # 預熱期間若已換後端，不覆寫新後端的狀態
                    self._asr_state = state

        self._enqueue(run)

    # ---- 轉錄與整理（在工作執行緒內執行的本體）----

    @staticmethod
    def _do_transcribe(snap: _Snapshot, audio: str | Path) -> Transcript:
        path = Path(audio)
        if not path.is_file():
            raise TranscribeError(f"找不到錄音檔：{path.name}")
        t = time.perf_counter()
        try:
            if isinstance(snap.asr, TimedTranscriber):  # 選用能力：有分段時間就保留，沒有照舊只回文字
                text, segments = snap.asr.transcribe_timed(str(path), snap.config.template.glossary)
            else:
                text, segments = snap.asr.transcribe(str(path), snap.config.template.glossary), ()
        except Exception as error:
            raise TranscribeError(_short(error)) from None
        return Transcript(text=text, backend=snap.asr.name, seconds=round(time.perf_counter() - t, 2),
                          segments=tuple(segments))

    @staticmethod
    def _do_extract(snap: _Snapshot, transcript: Transcript) -> CaseResult:
        template = snap.config.template

        def result(status, fields=None, missing=(), dropped=(), error=None) -> CaseResult:
            return CaseResult(status=status, transcript=transcript, fields=fields or {}, missing=missing,
                              dropped=dropped, template=template.name, error=error, at=_now())

        if snap.llm is None:
            return result("extract_skipped", error="未整理：尚未設定整理後端")
        if not transcript.text.strip():
            return result("extract_failed", error="逐字稿是空的")
        try:
            raw = snap.llm.complete(build_prompt(transcript.text, template), snap.config.timeout)
        except Exception as error:
            return result("extract_failed", error=_short(error))
        data = parse_json(raw if isinstance(raw, str) else "")
        if data is None:
            return result("extract_failed", error="模型回應無法解析為預期格式")
        fields, missing, dropped = verify_quotes(data, transcript.text, template)
        return result("ok", _locate_spans(fields, transcript), missing, dropped)

    @classmethod
    def _do_extract_safe(cls, snap: _Snapshot, transcript: Transcript) -> CaseResult:
        try:
            return cls._do_extract(snap, transcript)
        except Exception as error:  # 最後防線：不讓非預期錯誤吃掉已到手的逐字稿
            return CaseResult(status="extract_failed", transcript=transcript, fields={}, missing=(), dropped=(),
                              template=snap.config.template.name, error=_short(error), at=_now())

    @classmethod
    def _do_process(cls, snap: _Snapshot, audio: str | Path, extract: bool = True) -> CaseResult:
        try:
            transcript = cls._do_transcribe(snap, audio)
        except TranscribeError as error:
            return CaseResult(status="transcribe_failed", transcript=None, fields={}, missing=(), dropped=(),
                              template=snap.config.template.name, error=str(error), at=_now())
        if not extract:
            return CaseResult(status="extract_skipped", transcript=transcript, fields={}, missing=(), dropped=(),
                              template=snap.config.template.name, error=TRANSCRIBE_ONLY, at=_now())
        return cls._do_extract_safe(snap, transcript)

    # ---- 公開方法 ----

    def submit(self, source: str | Path | Transcript, *, extract: bool = True) -> Future[CaseResult]:
        """排入佇列，回 Future[CaseResult]。抓住當下設定，之後 reconfigure 不影響這筆。Future 不會帶後端例外。

        source 是錄音路徑 → 轉錄，extract=True（預設）再整理；extract=False 只轉錄，status＝extract_skipped、
        error＝TRANSCRIBE_ONLY。source 是 Transcript（例如從紀錄還原的逐字稿）→ 跳過轉錄、只重新整理，
        保留它的 segments（欄位照樣有 span）、backend、seconds。（0.3.0）
        """
        if isinstance(source, Transcript):
            if not extract:
                raise ValueError("submit：給逐字稿又指定 extract=False，沒有事可做")
            return self._enqueue(self._do_extract_safe, self._snap, source)
        return self._enqueue(self._do_process, self._snap, source, extract)

    def process(self, source: str | Path | Transcript, *, extract: bool = True) -> CaseResult:
        """同步版 submit：等前面排隊的工作做完才輪到這筆。不丟後端例外（參數錯誤的 ValueError 除外）。"""
        return self.submit(source, extract=extract).result()

    def transcribe(self, audio: str | Path) -> Transcript:
        """只轉錄（經同一條佇列）。失敗丟 TranscribeError——全模組只有這裡會丟後端錯誤。"""
        return self._enqueue(self._do_transcribe, self._snap, audio).result()

    def extract(self, transcript: str) -> CaseResult:
        """只整理已有的逐字稿（在呼叫端執行緒執行，不佔轉錄佇列）。不丟後端例外。"""
        text = transcript if isinstance(transcript, str) else ""
        return self._do_extract(self._snap, Transcript(text=text, backend="input", seconds=0.0))

    def reconfigure(self, config: Config) -> None:
        """換設定，不需重啟。新設定有錯就丟 ValueError、保留舊設定；已排隊的工作用舊設定跑完。"""
        snap = self._build(config)
        old = None
        with self._lock:
            if snap.asr.name != self._snap.asr.name:
                loaded = getattr(snap.asr, "loaded", False)
                self._asr_state = "已載入" if loaded else "未載入"
                old = self._snap.asr
            self._snap = snap
            closed = self._closed
        if old is not None and callable(getattr(old, "release", None)) and not closed:
            # 換了轉錄後端：舊模型排在佇列最後釋放——已排隊、仍用舊設定的工作先跑完（不釋放的話，
            # small→medium→turbo 每換一次多佔 0.5～1.6 GB）。不計入排隊數，畫面不顯示。
            self._executor.submit(old.release)

    def status(self) -> dict:
        snap = self._snap
        with self._lock:
            state = self._asr_state
            if state == "未載入" and getattr(snap.asr, "loaded", False):
                state = "已載入"
            return {"asr": snap.asr.name, "asr_state": state, "llm": snap.llm.name if snap.llm else None,
                    "template": snap.config.template.name, "queue": self._pending, "closed": self._closed}

    def close(self, wait: bool = False) -> None:
        """停止接受新工作。wait=False 時不等排隊中的工作（系統匣「結束」）；正在跑的那段仍會跑完才結束執行緒。"""
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=not wait)
