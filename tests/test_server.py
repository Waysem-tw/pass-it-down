"""本機 API；Host／Origin 檢查；設定改完立即套用；設定錯誤時仍可轉錄。
用 TestClient，不開真的連接埠。"""

import dataclasses
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.server import create_app  # noqa: E402
from app.service import Service  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402
from voice_core import Segment  # noqa: E402

TEXT = "我看到刀尖崩刃。應該是進給太快。我把進給調低。試切正常了。"
GOOD = json.dumps({
    "observed": {"text": "刀尖崩刃", "quote": "我看到刀尖崩刃"},
    "cause": {"text": "進給太快", "quote": "應該是進給太快"},
    "action": {"text": "調低進給", "quote": "我把進給調低"},
    "outcome": {"text": "", "quote": ""},
}, ensure_ascii=False)
PORT = 8700
BASE = f"http://127.0.0.1:{PORT}"


class FakeASR:
    name = "fake-asr"

    def transcribe(self, path, glossary):
        if Path(path).read_bytes() == b"bad":
            raise RuntimeError("無法解碼")
        return TEXT


class FakeLLM:
    name = "fake-llm"

    def complete(self, prompt, timeout):
        return GOOD


def hook(config):
    """換成假後端；gemini 沒金鑰時保留 dict，讓真的解析去丟「缺少金鑰」以測試退回只轉錄。"""
    llm = config.llm
    if isinstance(llm, dict) and (llm.get("api_key") or llm.get("type") == "openai"):
        llm = FakeLLM()
    return dataclasses.replace(config, asr=FakeASR(), llm=llm)


@pytest.fixture
def env(tmp_path):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"),
                        llm={"type": "openai", "base_url": "http://localhost:11434/v1", "model": "m"}))
    service = Service(store, config_hook=hook)
    client = TestClient(create_app(service, PORT), base_url=BASE)
    yield service, client, tmp_path
    service.close()


def audio(content=b"audio"):
    return {"file": ("錄音.webm", content, "audio/webm")}


# ---- 狀態與轉錄 ----

def test_status(env):
    _service, client, _ = env
    s = client.get("/v1/status").json()
    assert s["asr"] == "fake-asr" and s["llm"] == "fake-llm" and s["config_error"] is None and s["version"]


def test_openai_compatible_transcriptions(env):
    _s, client, _ = env
    r = client.post("/v1/audio/transcriptions", files=audio(), data={"model": "whisper-1"})
    assert r.status_code == 200 and r.json() == {"text": TEXT}
    r = client.post("/v1/audio/transcriptions", files=audio(), data={"response_format": "text"})
    assert r.text == TEXT
    r = client.post("/v1/audio/transcriptions", files=audio(b"bad"))
    assert r.status_code == 500 and "無法解碼" in r.json()["error"]["message"]


# ---- 紀錄流程 ----

def test_case_wait_returns_record(env):
    _s, client, _ = env
    r = client.post("/v1/cases?wait=true", files=audio())
    assert r.status_code == 200
    rec = r.json()
    assert rec["result"]["status"] == "ok" and rec["result"]["llm_backend"] == "fake-llm"
    assert rec["result"]["fields"]["observed"]["text"] == "刀尖崩刃" and rec["result"]["missing"] == ["outcome"]
    assert rec["audio"]["original_path"] == "錄音.webm" and rec["audio"]["copy"] == "audio.webm"
    assert rec["labels"]["observed"] == "看到什麼"


def test_case_async_then_get(env):
    _s, client, _ = env
    r = client.post("/v1/cases", files=audio())
    assert r.status_code == 202 and r.json()["status"] == "queued"
    rid = r.json()["id"]
    for _ in range(100):
        if client.get(f"/v1/cases/{rid}").json()["result"]["status"] != "queued":
            break
        time.sleep(0.05)
    assert client.get(f"/v1/cases/{rid}").json()["result"]["status"] == "ok"
    assert [x["id"] for x in client.get("/v1/cases").json()] == [rid]


def test_edit_export_delete(env):
    _s, client, _ = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    r = client.patch(f"/v1/cases/{rid}/fields/observed", json={"text": "刀尖崩一角"})
    assert r.status_code == 200 and r.json()["result"]["fields"]["observed"]["text"] == "刀尖崩刃"
    assert client.patch(f"/v1/cases/{rid}/fields/nope", json={"text": "x"}).status_code == 400
    md = client.get(f"/v1/cases/{rid}/export?format=md")
    assert md.status_code == 200 and "刀尖崩一角（已人工修正）" in md.text
    assert json.loads(client.get(f"/v1/cases/{rid}/export").content)["id"] == rid
    csv_r = client.get(f"/v1/export.csv?ids={rid}")
    assert csv_r.content.startswith(b"\xef\xbb\xbf") and "attachment" in csv_r.headers["content-disposition"]
    assert client.delete(f"/v1/cases/{rid}").status_code == 200
    assert client.get(f"/v1/cases/{rid}").status_code == 404


def test_missing_field_can_be_filled_by_hand(env):
    """未提及的欄位可人工補上；匯出顯示補上的內容與「原始整理：未提及」，不再印「（未提及）」。"""
    _s, client, _ = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    assert client.get(f"/v1/cases/{rid}").json()["result"]["missing"] == ["outcome"]
    r = client.patch(f"/v1/cases/{rid}/fields/outcome", json={"text": "試切正常，刀具續用"})
    assert r.status_code == 200 and r.json()["edits"]["outcome"]["text"] == "試切正常，刀具續用"
    md = client.get(f"/v1/cases/{rid}/export?format=md").text
    assert "試切正常，刀具續用（人工補上）" in md and "原始整理：未提及" in md and "（未提及）" not in md
    csv_text = client.get(f"/v1/export.csv?ids={rid}").content.decode("utf-8-sig")
    assert "試切正常，刀具續用" in csv_text


def test_not_found_and_bad_ids(env):
    _s, client, _ = env
    assert client.get("/v1/cases/2026-01-01_000000_abcd").status_code == 404
    assert client.get("/v1/cases/..%5C..%5Cwindows").status_code == 404
    assert client.get("/v1/export.csv?ids=2026-01-01_000000_abcd").status_code == 404


def test_empty_upload_rejected(env):
    _s, client, _ = env
    assert client.post("/v1/cases", files=audio(b"")).status_code == 400


def test_template_param_must_match(env):
    _s, client, _ = env
    assert client.post("/v1/cases", files=audio(), data={"template": "別的"}).status_code == 400


def test_upload_copy_dropped_when_keep_copy_off(env):
    service, client, _ = env
    service.apply_settings(dataclasses.replace(service.settings, keep_audio_copy=False))
    rec = client.post("/v1/cases?wait=true", files=audio()).json()
    for _ in range(50):
        rec = client.get(f"/v1/cases/{rec['id']}").json()
        if rec["audio"]["copy"] is None:
            break
        time.sleep(0.05)
    assert rec["audio"]["copy"] is None and not list((service.records.base / rec["id"]).glob("audio*"))
    assert rec["result"]["status"] == "ok"  # 處理時有副本可轉錄


# ---- 模板 ----

def test_templates_api(env):
    _s, client, _ = env
    assert [t["name"] for t in client.get("/v1/templates").json()] == ["維修四欄"]
    tpl = {"name": "巡檢", "context": "巡檢紀錄", "fields": [{"key": "eq", "label": "設備", "hint": "設備"}]}
    assert client.post("/v1/templates", json=tpl).status_code == 201
    assert client.post("/v1/templates", json=tpl).status_code == 409
    assert client.post("/v1/templates", json={"name": "x"}).status_code == 400
    assert client.put("/v1/templates/巡檢", json={**tpl, "context": "設備巡檢"}).json()["context"] == "設備巡檢"
    assert client.put("/v1/templates/沒有", json=tpl).status_code == 404
    assert client.delete("/v1/templates/維修四欄").status_code == 400  # 內建不可刪
    assert client.delete("/v1/templates/巡檢").status_code == 200


# ---- 設定 ----

def test_settings_put_applies_without_restart(env):
    service, client, _ = env
    view = client.get("/v1/settings").json()
    assert view["llm_key_set"] is False and "api_key" not in json.dumps(view)
    view["llm"] = None
    r = client.put("/v1/settings", json=view)
    assert r.status_code == 200 and r.json()["config_error"] is None
    assert client.get("/v1/status").json()["llm"] is None
    assert client.post("/v1/cases?wait=true", files=audio()).json()["result"]["status"] == "extract_skipped"


def test_settings_key_goes_to_keyring_not_response(env):
    service, client, _ = env
    view = client.get("/v1/settings").json()
    view["llm"] = {"type": "gemini", "model": "gemini-2.5-pro", "api_key": "SECRET-KEY-42"}
    r = client.put("/v1/settings", json=view)
    assert r.status_code == 200 and "SECRET-KEY-42" not in r.text and r.json()["llm_key_set"] is True
    assert "SECRET-KEY-42" not in service.settings_store.path.read_text(encoding="utf-8")
    assert service.settings_store.stored_key("llm") == ("SECRET-KEY-42", "gemini")


def test_missing_key_falls_back_to_transcribe_only(env):
    service, client, _ = env
    view = client.get("/v1/settings").json()
    view["llm"] = {"type": "gemini", "model": "gemini-2.5-pro"}  # 沒給金鑰
    r = client.put("/v1/settings", json=view)
    assert r.status_code == 200 and "缺少金鑰" in r.json()["config_error"]
    s = client.get("/v1/status").json()
    assert s["llm"] is None and "缺少金鑰" in s["config_error"]
    assert client.post("/v1/cases?wait=true", files=audio()).json()["result"]["status"] == "extract_skipped"


def test_settings_put_invalid(env):
    _s, client, _ = env
    view = client.get("/v1/settings").json()
    assert client.put("/v1/settings", json={**view, "port": 1}).status_code == 400
    assert client.put("/v1/settings", json={**view, "color": "red"}).status_code == 400


# ---- 清除金鑰----

def test_clear_key_removes_from_keyring_and_reapplies(env):
    service, client, _ = env
    view = client.get("/v1/settings").json()
    view["llm"] = {"type": "gemini", "model": "gemini-2.5-pro", "api_key": "SECRET-KEY-42"}
    client.put("/v1/settings", json=view)
    assert client.get("/v1/status").json()["llm"] == "fake-llm"
    r = client.delete("/v1/settings/keys/llm")
    assert r.status_code == 200 and r.json()["llm_key_set"] is False and "SECRET-KEY-42" not in r.text
    assert "缺少金鑰" in r.json()["config_error"]
    assert service.settings_store.secrets.get("llm") is None
    s = client.get("/v1/status").json()  # 執行中的程式不再持有金鑰：退回只轉錄
    assert s["llm"] is None and "缺少金鑰" in s["config_error"]
    assert client.post("/v1/cases?wait=true", files=audio()).json()["result"]["status"] == "extract_skipped"
    assert client.get("/v1/settings").json()["llm"]["type"] == "gemini"  # 只刪金鑰，不改其他設定


def test_clear_key_openai_without_key_still_works(env):
    service, client, _ = env
    view = client.get("/v1/settings").json()
    view["llm"] = {**view["llm"], "api_key": "LOCAL-KEY"}
    client.put("/v1/settings", json=view)
    r = client.delete("/v1/settings/keys/llm")
    assert r.status_code == 200 and r.json()["config_error"] is None
    assert service.settings_store.secrets.get("llm") is None
    assert client.get("/v1/status").json()["llm"] == "fake-llm"  # OpenAI 相容金鑰可留空


def test_clear_key_slot_checks_and_idempotent(env):
    _s, client, _ = env
    assert client.delete("/v1/settings/keys/gemini").status_code == 400
    assert client.delete("/v1/settings/keys/asr").status_code == 200  # 沒存過也不報錯
    r = client.delete("/v1/settings/keys/llm", headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403


# ---- 點原句播放----

class TimedFakeASR(FakeASR):
    """有分段時間的後端：每句一段、各 2 秒。"""

    def transcribe_timed(self, path, glossary):
        parts = [p + "。" for p in TEXT.split("。") if p]
        return self.transcribe(path, glossary), tuple(Segment(i * 2.0, i * 2.0 + 2.0, p) for i, p in enumerate(parts))


@pytest.fixture
def timed_env(tmp_path):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"),
                        llm={"type": "openai", "base_url": "http://localhost:11434/v1", "model": "m"}))
    service = Service(store, config_hook=lambda c: dataclasses.replace(hook(c), asr=TimedFakeASR()))
    client = TestClient(create_app(service, PORT), base_url=BASE)
    yield service, client
    service.close()


def test_record_keeps_segments_and_field_spans(timed_env):
    _s, client = timed_env
    rec = client.post("/v1/cases?wait=true", files=audio()).json()
    got = client.get(f"/v1/cases/{rec['id']}").json()["result"]
    assert [s["start"] for s in got["transcript"]["segments"]] == [0.0, 2.0, 4.0, 6.0]
    assert got["fields"]["observed"]["span"] == [0.0, 2.0] and got["fields"]["action"]["span"] == [4.0, 6.0]
    assert "span" not in got["fields"]["outcome"]  # 沒講到的欄位不寫區間


def test_text_only_backend_record_has_no_spans(env):
    _s, client, _ = env
    rec = client.post("/v1/cases?wait=true", files=audio()).json()
    got = client.get(f"/v1/cases/{rec['id']}").json()["result"]
    assert got["transcript"]["segments"] == [] and all("span" not in f for f in got["fields"].values())


def test_case_audio_serves_copy_with_range_and_404_without(timed_env):
    service, client = timed_env
    rec = client.post("/v1/cases?wait=true", files=audio(b"0123456789")).json()
    r = client.get(f"/v1/cases/{rec['id']}/audio")
    assert r.status_code == 200 and r.content == b"0123456789" and r.headers["content-type"] == "audio/webm"
    part = client.get(f"/v1/cases/{rec['id']}/audio", headers={"Range": "bytes=2-4"})
    assert part.status_code == 206 and part.content == b"234"  # 跳轉播放要靠 Range
    service.records.drop_audio_copy(rec["id"])
    assert client.get(f"/v1/cases/{rec['id']}/audio").status_code == 404
    assert client.get("/v1/cases/不存在/audio").status_code == 404


# ---- Host／Origin 防護 ----

def test_rejects_foreign_host(env):
    service, _client, _ = env
    evil = TestClient(create_app(service, PORT), base_url="http://evil.example.com")
    assert evil.get("/v1/status").status_code == 403
    rebind = TestClient(create_app(service, PORT), base_url="http://attacker.test:8700")
    assert rebind.get("/v1/settings").status_code == 403


def test_localhost_host_allowed(env):
    service, _c, _ = env
    assert TestClient(create_app(service, PORT), base_url=f"http://localhost:{PORT}").get("/v1/status").status_code == 200


def test_rejects_cross_site_write(env):
    _s, client, _ = env
    r = client.delete("/v1/templates/巡檢", headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403
    r = client.put("/v1/settings", json={}, headers={"Origin": "http://127.0.0.1:9999"})
    assert r.status_code == 403  # 別的埠也不行
    assert client.get("/v1/status", headers={"Origin": "https://evil.example.com"}).status_code == 200  # 讀取不擋


def test_same_origin_write_allowed(env):
    _s, client, _ = env
    r = client.post("/v1/cases", files=audio(), headers={"Origin": BASE})
    assert r.status_code == 202
