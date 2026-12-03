"""模板：情境、欄位、轉錄術語。使用者只能改這三樣；原句規則與輸出格式固定在 extract.py。

JSON 格式對應 waysem/voice-helper/template@1：
{"name", "context", "fields": [{"key", "label", "hint"}, ...], "glossary": [...], "builtin": bool}
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_KEY = re.compile(r"^[a-z][a-z0-9_]*$")
_TOP_KEYS = {"name", "context", "fields", "glossary", "builtin"}
_FIELD_KEYS = {"key", "label", "hint"}


class TemplateError(ValueError):
    """模板格式不合。訊息以「位置：原因」開頭，例如「fields[2].key：…」，讓設定頁能指出哪個欄位錯。"""


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TemplateError(f"{where}：必須是非空字串")
    return value.strip()


@dataclass(frozen=True)
class Field:
    key: str  # "observed"；需符合 ^[a-z][a-z0-9_]*$（同時是模型輸出 JSON 的鍵）
    label: str  # "看到什麼"
    hint: str  # 給模型的說明："技師看到什麼（現象、檢查到的狀況）"


@dataclass(frozen=True)
class Template:
    name: str  # "維修四欄"
    context: str  # 提示詞裡的情境，例如「工廠刀具維修紀錄」
    fields: tuple[Field, ...]
    glossary: tuple[str, ...] = ()  # 轉錄術語提示
    builtin: bool = False

    def __post_init__(self) -> None:
        # 直接建構與 from_dict 都走這裡：設定錯誤在建構時就丟，不留到處理錄音時才炸。
        _text(self.name, "name")
        _text(self.context, "context")
        if not isinstance(self.fields, tuple) or not self.fields:
            raise TemplateError("fields：至少要有一個欄位（tuple）")
        seen: set[str] = set()
        for i, f in enumerate(self.fields):
            where = f"fields[{i}]"
            if not isinstance(f, Field):
                raise TemplateError(f"{where}：必須是 Field")
            if not isinstance(f.key, str) or not _KEY.match(f.key):
                raise TemplateError(f"{where}.key：「{f.key}」不合格式，須為小寫英文字母開頭，只含小寫英文、數字、底線")
            if f.key in seen:
                raise TemplateError(f"{where}.key：「{f.key}」重複")
            seen.add(f.key)
            _text(f.label, f"{where}.label")
            _text(f.hint, f"{where}.hint")
        if not isinstance(self.glossary, tuple):
            raise TemplateError("glossary：必須是 tuple")
        for i, word in enumerate(self.glossary):
            _text(word, f"glossary[{i}]")
        if not isinstance(self.builtin, bool):
            raise TemplateError("builtin：必須是 true／false")

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "context": self.context,
            "fields": [{"key": f.key, "label": f.label, "hint": f.hint} for f in self.fields],
            "glossary": list(self.glossary),
            "builtin": self.builtin,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Template:
        """設定頁存的 JSON → Template。格式不合丟 TemplateError，訊息指出哪個欄位錯。

        字串前後空白會去掉；glossary 與 builtin 可省略。未知欄位視為錯誤（打錯鍵名不該被靜默忽略）。
        """
        if not isinstance(d, dict):
            raise TemplateError("模板：必須是 JSON 物件")
        unknown = sorted(set(d) - _TOP_KEYS)
        if unknown:
            raise TemplateError(f"{unknown[0]}：不認得的欄位（可用：{'、'.join(sorted(_TOP_KEYS))}）")
        for required in ("name", "context", "fields"):
            if required not in d:
                raise TemplateError(f"{required}：缺少此欄位")
        raw_fields = d["fields"]
        if not isinstance(raw_fields, list):
            raise TemplateError("fields：必須是陣列")
        fields = []
        for i, item in enumerate(raw_fields):
            where = f"fields[{i}]"
            if not isinstance(item, dict):
                raise TemplateError(f"{where}：必須是 JSON 物件")
            unknown = sorted(set(item) - _FIELD_KEYS)
            if unknown:
                raise TemplateError(f"{where}.{unknown[0]}：不認得的欄位（可用：key、label、hint）")
            for required in ("key", "label", "hint"):
                if required not in item:
                    raise TemplateError(f"{where}.{required}：缺少此欄位")
            key = item["key"].strip() if isinstance(item["key"], str) else item["key"]
            fields.append(Field(key, _text(item["label"], f"{where}.label"), _text(item["hint"], f"{where}.hint")))
        glossary = d.get("glossary", [])
        if not isinstance(glossary, list):
            raise TemplateError("glossary：必須是陣列")
        return cls(
            name=_text(d["name"], "name"),
            context=_text(d["context"], "context"),
            fields=tuple(fields),
            glossary=tuple(_text(w, f"glossary[{i}]") for i, w in enumerate(glossary)),
            builtin=d.get("builtin", False),
        )


# 內建預設：工廠刀具維修的四欄與常用術語。
# 個別工廠的刀號等專屬用語不放通用預設，由呼叫端自己的模板帶。
MAINTENANCE_4 = Template(
    name="維修四欄",
    context="工廠刀具維修紀錄",
    fields=(
        Field("observed", "看到什麼", "技師看到什麼（現象、檢查到的狀況）"),
        Field("cause", "判斷原因", "技師判斷的原因"),
        Field("action", "怎麼處理", "技師怎麼處理"),
        Field("outcome", "結果", "處理後的結果"),
    ),
    glossary=(
        "刀具", "刀把", "夾頭", "夾治具", "崩刃", "磨耗", "換刀",
        "試切", "校正", "切削力", "工件座標系", "G54", "主軸", "進給",
    ),
    builtin=True,
)
