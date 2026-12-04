"""
voice-core — 本機語音轉逐字稿，再整理成固定欄位、每欄可對回原句。

Public API
----------
VoiceHelper   : 深物件；轉錄＋整理、背景佇列、預熱、重新設定（一個行程建一個）
Config        : 設定（轉錄後端、整理後端、模板、逾時）
Template      : 模板（情境、欄位、轉錄術語）；Field 為單一欄位
MAINTENANCE_4 : 內建模板「看到／原因／處理／結果」
CaseResult    : 一次處理的結果；FieldValue（含原句播放區間 span）、Transcript（含分段 Segment）為其組成
verify_quotes : 原句比對純函式
Transcriber   : 自訂轉錄後端的 Protocol
TimedTranscriber : 選用擴充點：同時回分段時間（0.2.0 起）
LLM           : 自訂整理後端的 Protocol
TranscribeError : VoiceHelper.transcribe() 失敗時丟出
TRANSCRIBE_ONLY : submit(audio, extract=False) 結果的 error 字串（0.3.0 起）
is_local_url  : 網址是不是地端；地端一律直連、不走代理（0.4.0 起）
"""

from .asr import TimedTranscriber, Transcriber
from .extract import verify_quotes
from .helper import TRANSCRIBE_ONLY, Config, VoiceHelper
from .llm import LLM
from .net import is_local_url
from .results import CaseResult, FieldValue, Segment, Transcript, TranscribeError
from .templates import MAINTENANCE_4, Field, Template

__version__ = "0.4.0"
__all__ = [
    "VoiceHelper",
    "TRANSCRIBE_ONLY",
    "Config",
    "Template",
    "Field",
    "MAINTENANCE_4",
    "CaseResult",
    "FieldValue",
    "Transcript",
    "Segment",
    "TranscribeError",
    "verify_quotes",
    "is_local_url",
    "Transcriber",
    "TimedTranscriber",
    "LLM",
]
