"""核心的計算結果型別。全部不可變；人工修正等狀態屬於呼叫端（產品殼的紀錄庫），不放這裡。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Status = Literal["ok", "extract_skipped", "transcribe_failed", "extract_failed"]


class TranscribeError(RuntimeError):
    """轉錄失敗。只有 VoiceHelper.transcribe() 會丟；process()／submit() 改寫進 CaseResult.status。"""


@dataclass(frozen=True)
class FieldValue:
    text: str  # 整理後一句話；沒講到為 ""
    quote: str  # 逐字稿原句；比對通過才保留
    # 原句所在段落的 (開始秒, 結束秒)：從第一段開頭到最後一段結尾。
    # 轉錄後端沒給分段、或原句在逐字稿找不到位置時為 None。人工修正只改 text，span 跟著原句。
    span: tuple[float, float] | None = None


@dataclass(frozen=True)
class Segment:
    """轉錄的一段（選用能力，見 asr.TimedTranscriber）。"""

    start: float  # 秒
    end: float
    text: str  # 這段的逐字稿（已轉全形）；各段依序串起來、去頭尾空白＝Transcript.text


@dataclass(frozen=True)
class Transcript:
    text: str
    backend: str  # "local:small"、"openai:http://localhost:8000"
    seconds: float  # 轉錄耗時
    segments: tuple[Segment, ...] = ()  # 空＝後端沒給時間（只回文字的自訂後端、OpenAI 相容轉錄、extract() 直接給文字）


@dataclass(frozen=True)
class CaseResult:
    status: Status
    transcript: Transcript | None  # 轉錄成功就一定有，即使整理失敗
    fields: dict[str, FieldValue]  # 依 template.fields 順序；沒整理時為 {}
    missing: tuple[str, ...]  # 沒講到（或模型沒抽到）的 key
    dropped: tuple[str, ...]  # 模型給了但原句對不上、被清空的 key（⊂ missing）
    template: str
    error: str | None  # 失敗原因，給畫面顯示
    at: str  # ISO 時間
