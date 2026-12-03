"""整理邏輯：提示詞組裝（規則固定、只吃模板的情境與欄位）、JSON 容錯解析、原句比對。

原句比對規則：
忽略標點與空白比對；有內容必附原句；原句對不上就清空；「沒講到（missing）」與「被清空（dropped）」分開記。
防模型補話靠這裡的機器檢查，不靠提示語。
"""

from __future__ import annotations

import dataclasses
import json
import re

from .results import FieldValue, Transcript
from .templates import Template

# 比對原句時忽略標點與空白：語音轉文字的標點本來就是轉錄器猜的，模型照抄時常常改掉
_IGNORE = re.compile(r"[\s，。、！？；：「」『』（）()〔〕【】,.!?;:\"'…—\-]")

# 規則固定，使用者不能覆寫；模板只提供情境與欄位。
_RULES = """規則：
1. 只能用逐字稿裡**說話者自己說的內容**，不可推測、不可補充常識。沒講到的欄位，text 與 quote 都填空字串。
2. 每個欄位的 quote 必須是逐字稿中**一字不改**的連續原句，用來證明出處；text 是你整理後的一句話（繁體中文，30 字內）。
3. 一律輸出繁體中文。只輸出 JSON，不要任何說明文字。"""


def _norm(text: str) -> str:
    return _IGNORE.sub("", text or "")


def build_prompt(transcript: str, template: Template) -> str:
    """組出送給整理後端的完整提示詞。逐字稿放最後。"""
    field_lines = "\n".join(f"- {f.key}：{f.hint}" for f in template.fields)
    output_format = json.dumps(
        {f.key: {"text": "", "quote": ""} for f in template.fields}, ensure_ascii=False
    )
    return (
        f"你是{template.context}的整理員。下面是一段口述的逐字稿（語音轉文字，可能有錯字）。\n"
        f"請把它整理成 {len(template.fields)} 個欄位：\n"
        f"{field_lines}\n\n"
        f"{_RULES}\n\n"
        f"輸出格式：\n{output_format}\n\n"
        f"逐字稿：\n{(transcript or '').strip()}"
    )


def parse_json(raw: str) -> dict | None:
    """模型常把 JSON 包在 markdown 圍欄裡、或前後夾說明文字，容錯處理。解析不了或不是物件回 None。"""
    if not raw:
        return None
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    for candidate in (cleaned, match.group(0) if match else None):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def verify_quotes(
    raw: dict, transcript: str, template: Template
) -> tuple[dict[str, FieldValue], tuple[str, ...], tuple[str, ...]]:
    """逐欄檢查：text 有內容就必須附 quote，且 quote 必須出自逐字稿（忽略標點與空白）。

    回傳 (fields, missing, dropped)，三者都依 template.fields 順序：
      fields  ＝每個欄位都有一筆；沒通過的為 FieldValue("", "")
      missing ＝沒講到（或模型沒抽到）的欄位
      dropped ＝模型給了內容但原句對不上、被清空的欄位（必在 missing 內）

    quote 去掉標點與空白後是空字串（例如只有「。」）時視為沒附原句、清空：
    空字串必定「出現在」逐字稿裡，直接比對會誤放行。
    """
    data = raw if isinstance(raw, dict) else {}
    source = _norm(transcript)
    fields: dict[str, FieldValue] = {}
    missing: list[str] = []
    dropped: list[str] = []
    for f in template.fields:
        item = data.get(f.key) if isinstance(data.get(f.key), dict) else {}
        text = str(item.get("text") or "").strip()
        quote = str(item.get("quote") or "").strip()
        if not text:
            fields[f.key] = FieldValue("", "")
            missing.append(f.key)
            continue
        norm_quote = _norm(quote)
        if not norm_quote or norm_quote not in source:
            fields[f.key] = FieldValue("", "")
            missing.append(f.key)
            dropped.append(f.key)
            continue
        fields[f.key] = FieldValue(text, quote)
    return fields, tuple(missing), tuple(dropped)


def _locate_spans(fields: dict[str, FieldValue], transcript: Transcript) -> dict[str, FieldValue]:
    """替每個有原句的欄位補上播放區間 span：原句所在第一段的開頭到最後一段的結尾。

    找位置用與 verify_quotes 同一套正規化（忽略標點與空白），取第一次出現——比對過的原句一定找得到。
    沒有分段、分段串起來與逐字稿不符（自訂後端給錯）、或找不到原句時，span 維持 None，不報錯。
    """
    segments = transcript.segments
    text = transcript.text
    joined = "".join(s.text for s in segments)
    if not segments or joined.strip() != text:
        return fields
    lead = len(joined) - len(joined.lstrip())  # 逐字稿去掉的開頭空白，位置要扣回來
    ends: list[int] = []  # 每段在逐字稿裡的結束位置（不含）
    pos = -lead
    for s in segments:
        pos += len(s.text)
        ends.append(pos)
    kept = [i for i, ch in enumerate(text) if not _IGNORE.match(ch)]  # 正規化後第 k 字 → 原文位置
    norm = "".join(text[i] for i in kept)

    def segment_at(index: int) -> int:
        return next(k for k, end in enumerate(ends) if index < end)

    out: dict[str, FieldValue] = {}
    for key, fv in fields.items():
        quote = _norm(fv.quote)
        at = norm.find(quote) if quote else -1
        if at < 0:
            out[key] = fv
            continue
        first, last = segment_at(kept[at]), segment_at(kept[at + len(quote) - 1])
        out[key] = dataclasses.replace(fv, span=(segments[first].start, segments[last].end))
    return out
