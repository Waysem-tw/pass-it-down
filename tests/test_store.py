"""修正後原始結果仍在；CSV 用 Excel 開不亂碼（UTF-8 BOM）。"""

import csv
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.store import RecordStore  # noqa: E402
from voice_core import CaseResult, FieldValue, Transcript  # noqa: E402

LABELS = {"observed": "看到什麼", "cause": "判斷原因", "action": "怎麼處理", "outcome": "結果"}


def _result(status="ok", missing=("cause",), dropped=()):
    fields = {} if status != "ok" else {
        "observed": FieldValue("刀尖崩刃", "我看到刀尖崩刃"),
        "cause": FieldValue("", ""),
        "action": FieldValue("換刀", "我把刀換掉"),
        "outcome": FieldValue("", "") if "outcome" in dropped else FieldValue("正常", "就正常了"),
    }
    return CaseResult(status=status, transcript=Transcript("我看到刀尖崩刃，我把刀換掉，就正常了。", "local:small", 6.1),
                      fields=fields, missing=tuple(missing) if status == "ok" else (),
                      dropped=tuple(dropped), template="維修四欄",
                      error=None if status == "ok" else "未整理：尚未設定整理後端", at="2026-11-25T10:00:00")


@pytest.fixture
def audio(tmp_path):
    p = tmp_path / "來源" / "錄音.WEBM"
    p.parent.mkdir()
    p.write_bytes(b"audio-bytes")
    return p


@pytest.fixture
def store(tmp_path):
    return RecordStore(tmp_path / "紀錄")


def test_create_with_copy(store, audio):
    r = store.create(audio, "維修四欄")
    folder = store.base / r["id"]
    assert (folder / "audio.webm").read_bytes() == b"audio-bytes"
    assert r["audio"] == {"original_path": str(audio), "copy": "audio.webm"}
    assert r["result"]["status"] == "queued"
    assert store.audio_path(r["id"]) == folder / "audio.webm"


def test_create_without_copy(store, audio):
    r = store.create(audio, "維修四欄", keep_copy=False)
    assert r["audio"]["copy"] is None and store.audio_path(r["id"]) == audio
    assert not list((store.base / r["id"]).glob("audio*"))


def test_set_result_and_get(store, audio):
    r = store.create(audio, "維修四欄")
    store.set_result(r["id"], _result(), llm_backend="gemini:gemini-2.5-pro", labels=LABELS)
    got = store.get(r["id"])
    assert got["result"]["status"] == "ok"
    assert got["result"]["fields"]["observed"] == {"text": "刀尖崩刃", "quote": "我看到刀尖崩刃"}
    assert got["result"]["transcript"]["backend"] == "local:small"
    assert got["result"]["llm_backend"] == "gemini:gemini-2.5-pro" and got["labels"] == LABELS


def test_edit_keeps_original(store, audio):
    r = store.create(audio, "維修四欄")
    store.set_result(r["id"], _result())
    store.edit_field(r["id"], "observed", "  刀尖崩了一角  ")
    got = store.get(r["id"])
    assert got["result"]["fields"]["observed"]["text"] == "刀尖崩刃"  # 原始整理結果仍在
    assert got["edits"]["observed"]["text"] == "刀尖崩了一角" and got["edits"]["observed"]["at"]
    eff = store.effective_fields(got)["observed"]
    assert eff == {"text": "刀尖崩了一角", "quote": "我看到刀尖崩刃", "edited": True, "original": "刀尖崩刃"}


def test_edit_rejects_unknown_field_and_unextracted(store, audio):
    r = store.create(audio, "維修四欄")
    with pytest.raises(ValueError, match="尚未整理"):
        store.edit_field(r["id"], "observed", "x")  # 還在排隊
    store.set_result(r["id"], _result())
    with pytest.raises(ValueError):
        store.edit_field(r["id"], "nope", "x")


def test_list_newest_first_and_paging(store, audio, monkeypatch):
    import app.store as mod
    from datetime import datetime as real

    # create() 會呼叫 now() 兩次（編號、created_at），每個時間給兩次
    times = iter([t for t in ("2026-11-25 10:00:01", "2026-11-25 10:00:02", "2026-11-25 10:00:03") for _ in range(2)])

    class FakeDT(real):
        @classmethod
        def now(cls, tz=None):
            return real.fromisoformat(next(times))

    monkeypatch.setattr(mod, "datetime", FakeDT)
    ids = [store.create(audio, "維修四欄")["id"] for _ in range(3)]
    monkeypatch.setattr(mod, "datetime", real)
    assert [r["id"] for r in store.list()] == ids[::-1]
    assert [r["id"] for r in store.list(limit=1, offset=1)] == [ids[1]]


def test_list_same_second_keeps_creation_order(store, audio, monkeypatch):
    """同一秒建立的多筆（一次拖好幾個檔）：編號尾碼是亂數，不能讓它決定先後。"""
    import time

    import app.store as mod
    from datetime import datetime as real

    class FakeDT(real):
        @classmethod
        def now(cls, tz=None):
            return real.fromisoformat("2026-11-26 12:00:00")

    monkeypatch.setattr(mod, "datetime", FakeDT)
    ids = []
    for _ in range(5):
        ids.append(store.create(audio, "維修四欄")["id"])
        time.sleep(0.03)  # 資料夾建立時間要分得開（exFAT 解析度 10 ms）
    monkeypatch.setattr(mod, "datetime", real)
    assert len({i[:17] for i in ids}) == 1
    assert [r["id"] for r in store.list()] == ids[::-1]


def test_list_skips_broken_folders(store, audio):
    good = store.create(audio, "維修四欄")
    (store.base / "2026-01-01_000000_ffff").mkdir()  # 沒有 record.json
    (store.base / "不是紀錄").mkdir()
    assert [r["id"] for r in store.list()] == [good["id"]]


def test_list_empty_when_no_base(tmp_path):
    assert RecordStore(tmp_path / "不存在").list() == []


def test_delete_only_selected(store, audio):
    a, b = store.create(audio, "維修四欄"), store.create(audio, "維修四欄")
    store.delete(a["id"])
    assert not (store.base / a["id"]).exists() and (store.base / b["id"]).exists()
    with pytest.raises(KeyError):
        store.get(a["id"])


@pytest.mark.parametrize("bad", ["../外面", "..\\x", "2026-11-25_100000_zzzz", "", None])
def test_rejects_bad_ids(store, bad):
    with pytest.raises(KeyError):
        store.delete(bad)  # type: ignore[arg-type]


def test_missing_audio_raises(store, tmp_path):
    with pytest.raises(FileNotFoundError):
        store.create(tmp_path / "沒有.wav", "維修四欄")


# ---- 匯出 ----

def test_export_csv_has_bom_and_labels(store, audio):
    a = store.create(audio, "維修四欄")
    store.set_result(a["id"], _result(), labels=LABELS)
    store.edit_field(a["id"], "action", "換新刀")
    b = store.create(audio, "維修四欄")
    store.set_result(b["id"], _result(status="extract_skipped"))
    data = store.export_csv([a["id"], b["id"]])
    assert data.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM：Excel 依此判斷編碼
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    assert rows[0][:4] == ["編號", "時間", "模板", "狀態"]
    assert "怎麼處理" in rows[0] and "怎麼處理（已修正）" in rows[0]
    row_a = dict(zip(rows[0], rows[1]))
    assert row_a["怎麼處理"] == "換新刀" and row_a["怎麼處理（已修正）"] == "是"
    assert row_a["怎麼處理（原句）"] == "我把刀換掉"
    assert rows[2][3].startswith("未整理")


def test_export_markdown_marks_states(store, audio):
    r = store.create(audio, "維修四欄")
    store.set_result(r["id"], _result(missing=("cause", "outcome"), dropped=("outcome",)), labels=LABELS)
    store.edit_field(r["id"], "observed", "刀尖崩一角")
    md = store.export_markdown(r["id"])
    assert "## 判斷原因\n\n（未提及）" in md
    assert "## 結果\n\n（被清空：原句在逐字稿裡找不到）" in md
    assert "刀尖崩一角（已人工修正）" in md and "原始整理：刀尖崩刃" in md
    assert "> 原句：我看到刀尖崩刃" in md


def test_export_json_roundtrip(store, audio):
    r = store.create(audio, "維修四欄")
    assert json.loads(store.export_json(r["id"])) == store.get(r["id"])
