"""模板 JSON 來回讀寫一致；不合格式時報出哪個欄位錯。"""

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from voice_core import MAINTENANCE_4, Field, Template  # noqa: E402
from voice_core.templates import TemplateError  # noqa: E402

GOOD = {
    "name": "設備巡檢",
    "context": "設備巡檢紀錄",
    "fields": [
        {"key": "equipment", "label": "設備", "hint": "提到的設備名稱"},
        {"key": "severity_2", "label": "嚴重度", "hint": "嚴重程度"},
    ],
    "glossary": ["空壓機", "油壓"],
    "builtin": False,
}


def _bad(mutate):
    d = copy.deepcopy(GOOD)
    mutate(d)
    return d


# ---- 來回一致 ----

def test_roundtrip_builtin_through_json_text():
    text = json.dumps(MAINTENANCE_4.to_dict(), ensure_ascii=False)
    assert Template.from_dict(json.loads(text)) == MAINTENANCE_4


def test_roundtrip_custom():
    t = Template.from_dict(GOOD)
    assert t.to_dict() == GOOD
    assert Template.from_dict(t.to_dict()) == t


def test_roundtrip_through_file(tmp_path):
    p = tmp_path / "模板.json"
    p.write_text(json.dumps(MAINTENANCE_4.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    assert Template.from_dict(json.loads(p.read_text(encoding="utf-8"))) == MAINTENANCE_4


def test_optional_keys_and_whitespace():
    d = {"name": " 巡檢 ", "context": "紀錄", "fields": [{"key": " eq ", "label": " 設備 ", "hint": "說明"}]}
    t = Template.from_dict(d)
    assert t.name == "巡檢" and t.fields[0] == Field("eq", "設備", "說明")
    assert t.glossary == () and t.builtin is False


# ---- 報出哪個欄位錯 ----

@pytest.mark.parametrize(
    "mutate, where",
    [
        (lambda d: d.pop("name"), "name："),
        (lambda d: d.update(context="  "), "context："),
        (lambda d: d.update(fields=[]), "fields："),
        (lambda d: d.update(fields="observed"), "fields："),
        (lambda d: d["fields"].append("x"), "fields[2]："),
        (lambda d: d["fields"][1].update(key="Severity"), "fields[1].key："),
        (lambda d: d["fields"][1].update(key="2nd"), "fields[1].key："),
        (lambda d: d["fields"][1].update(key="equipment"), "fields[1].key："),  # 重複
        (lambda d: d["fields"][0].pop("hint"), "fields[0].hint："),
        (lambda d: d["fields"][0].update(label=3), "fields[0].label："),
        (lambda d: d["fields"][0].update(prompt="覆寫規則"), "fields[0].prompt："),  # 只開情境、欄位、術語
        (lambda d: d.update(glossary="空壓機"), "glossary："),
        (lambda d: d["glossary"].append(""), "glossary[2]："),
        (lambda d: d.update(builtin="yes"), "builtin："),
        (lambda d: d.update(rules="自訂規則"), "rules："),  # 未知欄位不靜默忽略
    ],
)
def test_error_points_to_field(mutate, where):
    with pytest.raises(TemplateError) as e:
        Template.from_dict(_bad(mutate))
    assert str(e.value).startswith(where), str(e.value)


def test_not_a_dict():
    with pytest.raises(TemplateError):
        Template.from_dict([GOOD])  # type: ignore[arg-type]


def test_template_error_is_value_error():
    assert issubclass(TemplateError, ValueError)


# ---- 直接建構也驗證 ----

def test_direct_construction_validates():
    with pytest.raises(TemplateError, match="fields"):
        Template("空", "情境", ())
    with pytest.raises(TemplateError, match=r"fields\[0\]\.key"):
        Template("x", "情境", (Field("Bad Key", "a", "b"),))
    with pytest.raises(TemplateError, match="fields"):
        Template("x", "情境", [Field("ok", "a", "b")])  # type: ignore[arg-type]
