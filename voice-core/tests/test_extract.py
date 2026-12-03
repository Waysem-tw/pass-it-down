"""原句比對、JSON 容錯解析、提示詞組裝。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from voice_core import MAINTENANCE_4, Field, FieldValue, Segment, Template, Transcript, verify_quotes  # noqa: E402
from voice_core.extract import _locate_spans, build_prompt, parse_json  # noqa: E402

TRANSCRIPT = "我看到刀尖有一點崩刃，表面也有震紋。應該是進給太快，我把進給調低兩成，換了一把新刀，試切以後表面正常了。"


def _raw(**items):
    return {k: {"text": t, "quote": q} for k, (t, q) in items.items()}


# ---- verify_quotes：四種情況 ----

def test_pass():
    raw = _raw(observed=("刀尖崩刃、有震紋", "我看到刀尖有一點崩刃，表面也有震紋"))
    fields, missing, dropped = verify_quotes(raw, TRANSCRIPT, MAINTENANCE_4)
    assert fields["observed"] == FieldValue("刀尖崩刃、有震紋", "我看到刀尖有一點崩刃，表面也有震紋")
    assert "observed" not in missing and "observed" not in dropped


def test_not_mentioned():
    raw = _raw(observed=("刀尖崩刃", "刀尖有一點崩刃"), cause=("", ""))
    fields, missing, dropped = verify_quotes(raw, TRANSCRIPT, MAINTENANCE_4)
    assert fields["cause"] == FieldValue("", "")
    assert "cause" in missing and "cause" not in dropped


def test_quote_mismatch_dropped():
    raw = _raw(cause=("主軸軸承老化", "主軸軸承已經老化了"))  # 模型自己補的，逐字稿沒有
    fields, missing, dropped = verify_quotes(raw, TRANSCRIPT, MAINTENANCE_4)
    assert fields["cause"] == FieldValue("", "")
    assert "cause" in missing and "cause" in dropped


def test_punctuation_and_space_differences_pass():
    # 模型改了標點、加了空白、半形逗號——忽略後仍是原句
    raw = _raw(action=("進給調低兩成並換刀", "我把進給調低兩成, 換了一把新刀"))
    fields, _missing, dropped = verify_quotes(raw, TRANSCRIPT, MAINTENANCE_4)
    assert fields["action"].text == "進給調低兩成並換刀"
    assert fields["action"].quote == "我把進給調低兩成, 換了一把新刀"  # 保留模型給的原樣
    assert "action" not in dropped


# ---- verify_quotes：邊界 ----

def test_text_without_quote_dropped():
    fields, missing, dropped = verify_quotes(_raw(outcome=("表面正常", "")), TRANSCRIPT, MAINTENANCE_4)
    assert fields["outcome"] == FieldValue("", "")
    assert "outcome" in dropped and "outcome" in missing


def test_punctuation_only_quote_dropped():
    # 去標點後為空字串的原句不放行
    fields, _missing, dropped = verify_quotes(_raw(outcome=("表面正常", "。")), TRANSCRIPT, MAINTENANCE_4)
    assert fields["outcome"] == FieldValue("", "")
    assert "outcome" in dropped


def test_quote_must_be_contiguous():
    # 兩段原句拼起來不算：逐字稿裡不是連續的
    raw = _raw(action=("調低進給、試切正常", "我把進給調低兩成試切以後表面正常了"))
    _fields, _missing, dropped = verify_quotes(raw, TRANSCRIPT, MAINTENANCE_4)
    assert "action" in dropped


def test_malformed_items_treated_as_missing():
    raw = {"observed": "崩刃", "cause": None, "action": ["x"], "outcome": {"text": 123, "quote": None}}
    fields, missing, dropped = verify_quotes(raw, TRANSCRIPT, MAINTENANCE_4)
    assert missing == ("observed", "cause", "action", "outcome")
    assert dropped == ("outcome",)  # text 轉成 "123" 有內容、沒有原句


def test_non_dict_raw_all_missing():
    fields, missing, dropped = verify_quotes(None, TRANSCRIPT, MAINTENANCE_4)  # type: ignore[arg-type]
    assert missing == tuple(f.key for f in MAINTENANCE_4.fields)
    assert dropped == ()
    assert all(v == FieldValue("", "") for v in fields.values())


def test_every_field_present_in_template_order_and_extra_keys_ignored():
    raw = _raw(outcome=("表面正常", "表面正常了"), observed=("崩刃", "崩刃"), extra=("x", "x"))
    fields, missing, _dropped = verify_quotes(raw, TRANSCRIPT, MAINTENANCE_4)
    assert list(fields) == ["observed", "cause", "action", "outcome"]
    assert missing == ("cause", "action")


def test_custom_template():
    t = Template("巡檢", "設備巡檢紀錄", (Field("equipment", "設備", "提到的設備"), Field("severity", "嚴重度", "嚴重程度")))
    fields, missing, _dropped = verify_quotes(_raw(equipment=("刀", "新刀")), TRANSCRIPT, t)
    assert list(fields) == ["equipment", "severity"]
    assert missing == ("severity",)


def test_strips_whitespace_around_text_and_quote():
    fields, _m, _d = verify_quotes(_raw(observed=("  崩刃 ", " 刀尖有一點崩刃 ")), TRANSCRIPT, MAINTENANCE_4)
    assert fields["observed"] == FieldValue("崩刃", "刀尖有一點崩刃")


# ---- parse_json ----

def test_parse_plain():
    assert parse_json('{"a": 1}') == {"a": 1}


def test_parse_fenced():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_parse_with_surrounding_prose():
    assert parse_json('好的，以下是結果：\n{"a": {"text": "x"}}\n希望有幫助') == {"a": {"text": "x"}}


def test_parse_failures_return_none():
    for raw in ("", "不是 JSON", "[1, 2]", "```\n```", '{"a": '):
        assert parse_json(raw) is None, raw


# ---- build_prompt ----

def test_prompt_uses_template_and_fixed_rules():
    p = build_prompt("  逐字稿內容  ", MAINTENANCE_4)
    assert p.startswith("你是工廠刀具維修紀錄的整理員。")
    assert "請把它整理成 4 個欄位" in p
    for f in MAINTENANCE_4.fields:
        assert f"- {f.key}：{f.hint}" in p
    assert "一字不改" in p and "不可推測" in p
    assert p.endswith("逐字稿：\n逐字稿內容")


def test_prompt_output_format_is_valid_json_with_template_keys():
    t = Template("巡檢", "設備巡檢紀錄", (Field("equipment", "設備", "提到的設備"),))
    p = build_prompt("x", t)
    fmt = p.split("輸出格式：\n", 1)[1].split("\n\n", 1)[0]
    assert json.loads(fmt) == {"equipment": {"text": "", "quote": ""}}


# ---- 原句播放區間----

SEGS = (Segment(0.0, 2.5, " 我看到刀尖崩刃，"), Segment(2.5, 5.0, "應該是進給太快。"),
        Segment(5.0, 8.0, "我把進給調低，試切"), Segment(8.0, 9.5, "正常了。 "))
TIMED = Transcript(text="".join(s.text for s in SEGS).strip(), backend="t", seconds=0, segments=SEGS)


def _spans(fields, transcript=TIMED):
    return {k: v.span for k, v in _locate_spans(fields, transcript).items()}


def test_span_within_one_segment_and_ignores_punctuation():
    got = _spans({"observed": FieldValue("刀尖崩刃", "我看到刀尖崩刃"),
                  "cause": FieldValue("進給太快", "應該是進給太快！")})  # 標點不同照樣找得到（同 verify_quotes）
    assert got == {"observed": (0.0, 2.5), "cause": (2.5, 5.0)}


def test_span_across_segments_runs_first_start_to_last_end():
    got = _spans({"outcome": FieldValue("試切正常", "試切 正常了")})  # 跨第 3、4 段，中間有空白
    assert got == {"outcome": (5.0, 9.5)}


def test_span_none_when_no_segments_mismatch_or_not_found():
    plain = Transcript(text=TIMED.text, backend="t", seconds=0)  # 只回文字的後端
    assert _spans({"observed": FieldValue("x", "我看到刀尖崩刃")}, plain) == {"observed": None}
    bad = Transcript(text=TIMED.text + "多一句", backend="t", seconds=0, segments=SEGS)  # 分段與逐字稿不符
    assert _spans({"observed": FieldValue("x", "我看到刀尖崩刃")}, bad) == {"observed": None}
    assert _spans({"observed": FieldValue("x", "完全沒講過")}) == {"observed": None}
    assert _spans({"observed": FieldValue("", "")}) == {"observed": None}  # 沒講到的欄位


def test_span_keeps_text_and_quote_unchanged():
    out = _locate_spans({"observed": FieldValue("刀尖崩刃", "我看到刀尖崩刃")}, TIMED)["observed"]
    assert (out.text, out.quote, out.span) == ("刀尖崩刃", "我看到刀尖崩刃", (0.0, 2.5))
