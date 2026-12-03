"""自動整理開關、重新整理、重新轉錄、處理中不重跑與人工修正。

全部用假後端與暫存設定資料夾（FakeSecrets），不碰本機認證管理員與真的 %APPDATA%。
"""

import dataclasses
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.server import create_app  # noqa: E402
from app.service import Service  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from tests.test_server import BASE, PORT, FakeASR, TimedFakeASR, audio, hook  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402
from voice_core import TRANSCRIBE_ONLY  # noqa: E402

OPENAI = {"type": "openai", "base_url": "http://localhost:11434/v1", "model": "m"}


class GateASR(TimedFakeASR):
    """gate 沒開就卡住：用來製造「正在處理中」。"""

    def __init__(self, gate: threading.Event):
        self.gate = gate

    def transcribe(self, path, glossary):
        self.gate.wait(5)
        return super().transcribe(path, glossary)


def make_env(tmp_path, asr_factory=TimedFakeASR, **settings):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"), llm=OPENAI, **settings))
    service = Service(store, config_hook=lambda c: dataclasses.replace(hook(c), asr=asr_factory()))
    return service, TestClient(create_app(service, PORT), base_url=BASE)


@pytest.fixture
def env(tmp_path):
    service, client = make_env(tmp_path)
    yield service, client
    service.close()


def wait_done(client, rid, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        rec = client.get(f"/v1/cases/{rid}").json()
        if not rec["busy"] and rec["result"]["status"] != "queued":
            return rec
        time.sleep(0.05)
    raise AssertionError(f"{rid} 沒有在 {timeout} 秒內完成")


# ---- 自動整理開關 ----

def test_auto_extract_defaults_on_and_validates():
    assert Settings().auto_extract is True
    with pytest.raises(ValueError):
        Settings.from_dict({"auto_extract": "yes"})


def test_auto_extract_off_transcribes_only(env):
    service, client = env
    service.apply_settings(dataclasses.replace(service.settings, auto_extract=False))
    rec = wait_done(client, client.post("/v1/cases", files=audio()).json()["id"])
    r = rec["result"]
    assert r["status"] == "extract_skipped" and r["error"] == TRANSCRIBE_ONLY
    assert r["transcript"]["text"] and r["fields"] == {} and r["llm_backend"] is None


def test_api_extract_param_overrides_switch(env):
    service, client = env
    service.apply_settings(dataclasses.replace(service.settings, auto_extract=False))
    assert client.post("/v1/cases?wait=true&extract=true", files=audio()).json()["result"]["status"] == "ok"
    service.apply_settings(dataclasses.replace(service.settings, auto_extract=True))
    r = client.post("/v1/cases?wait=true&extract=false", files=audio()).json()["result"]
    assert r["status"] == "extract_skipped" and r["error"] == TRANSCRIBE_ONLY


def test_watch_folder_path_follows_switch(env, tmp_path):
    """監看資料夾走 Service.submit 不帶 extract：照開關。"""
    service, client = env
    service.apply_settings(dataclasses.replace(service.settings, auto_extract=False))
    src = tmp_path / "收件匣.webm"
    src.write_bytes(b"audio")
    record, future = service.submit(src)
    future.result(5)
    assert wait_done(client, record["id"])["result"]["error"] == TRANSCRIBE_ONLY


# ---- 重新整理 ----

def test_reextract_after_adding_backend_keeps_transcript_info_and_spans(env):
    """使用者實際情境：先沒設整理後端 → 錄音只有逐字稿 → 補設定 → 重新整理。"""
    service, client = env
    service.apply_settings(dataclasses.replace(service.settings, llm=None))
    first = client.post("/v1/cases?wait=true", files=audio()).json()
    assert first["result"]["status"] == "extract_skipped"
    before = first["result"]["transcript"]
    service.apply_settings(dataclasses.replace(service.settings, llm=OPENAI))
    r = client.post(f"/v1/cases/{first['id']}/reextract")
    assert r.status_code == 202 and r.json()["result"]["status"] == "queued"
    got = wait_done(client, first["id"])["result"]
    assert got["status"] == "ok" and got["llm_backend"] == "fake-llm" and got["error"] is None
    assert got["transcript"] == before  # 轉錄後端、秒數、分段原樣
    assert got["fields"]["observed"]["span"] == [0.0, 2.0]  # ▶ 聽原句照樣有


def test_reextract_clears_manual_edits(env):
    _s, client = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    client.patch(f"/v1/cases/{rid}/fields/observed", json={"text": "人工改的"})
    assert client.get(f"/v1/cases/{rid}").json()["edits"]
    client.post(f"/v1/cases/{rid}/reextract")
    rec = wait_done(client, rid)
    assert rec["edits"] == {} and rec["result"]["fields"]["observed"]["text"] == "刀尖崩刃"


def test_reextract_refused_without_transcript(env):
    _s, client = env
    rid = client.post("/v1/cases?wait=true", files=audio(b"bad")).json()["id"]  # 轉錄失敗、沒有逐字稿
    r = client.post(f"/v1/cases/{rid}/reextract")
    assert r.status_code == 409 and "重新轉錄" in r.json()["detail"]
    assert client.post("/v1/cases/不存在/reextract").status_code == 404


def test_reextract_failure_keeps_transcript(env):
    service, client = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    before = client.get(f"/v1/cases/{rid}").json()["result"]["transcript"]
    service.helper.reconfigure(dataclasses.replace(service.settings_store.to_config(service.settings),  # 整理會逾時
                                                   asr=TimedFakeASR(), llm=_FailLLM()))
    client.post(f"/v1/cases/{rid}/reextract")
    got = wait_done(client, rid)["result"]
    assert got["status"] == "extract_failed" and got["transcript"] == before


class _FailLLM:
    name = "fail-llm"

    def complete(self, prompt, timeout):
        raise TimeoutError("太慢")


# ---- 重新轉錄 ----

def test_retranscribe_from_copy_follows_switch(env):
    service, client = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    service.apply_settings(dataclasses.replace(service.settings, auto_extract=False))
    assert client.post(f"/v1/cases/{rid}/retranscribe").status_code == 202
    got = wait_done(client, rid)["result"]
    assert got["status"] == "extract_skipped" and got["error"] == TRANSCRIBE_ONLY and got["transcript"]["text"]


def test_retranscribe_refused_without_copy(env):
    service, client = env
    service.apply_settings(dataclasses.replace(service.settings, keep_audio_copy=False))
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    for _ in range(50):
        if client.get(f"/v1/cases/{rid}").json()["audio"]["copy"] is None:
            break
        time.sleep(0.05)
    r = client.post(f"/v1/cases/{rid}/retranscribe")
    assert r.status_code == 409 and "錄音副本" in r.json()["detail"]


def test_retranscribe_failure_restores_old_result(env):
    service, client = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    before = client.get(f"/v1/cases/{rid}").json()["result"]
    service.records.audio_copy(rid).write_bytes(b"bad")  # 副本壞掉 → 轉錄失敗
    client.post(f"/v1/cases/{rid}/retranscribe")
    got = wait_done(client, rid)["result"]
    assert got["status"] == "ok" and got["transcript"] == before["transcript"] and got["fields"] == before["fields"]
    assert "重新轉錄失敗" in got["error"] and "無法解碼" in got["error"]


# ---- 處理中不重跑；中斷留下的 queued 可重跑 ----

def test_busy_record_refuses_second_rerun(tmp_path):
    gate = threading.Event()
    service, client = make_env(tmp_path, asr_factory=lambda: GateASR(gate))
    try:
        gate.set()
        rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
        gate.clear()
        client.post("/v1/cases", files=audio())  # 新的一筆卡在轉錄，佔住佇列
        assert client.post(f"/v1/cases/{rid}/reextract").status_code == 202
        assert client.get(f"/v1/cases/{rid}").json()["busy"] is True
        assert [r["busy"] for r in client.get("/v1/cases").json() if r["id"] == rid] == [True]
        r = client.post(f"/v1/cases/{rid}/reextract")
        assert r.status_code == 409 and "處理中" in r.json()["detail"]
        assert client.post(f"/v1/cases/{rid}/retranscribe").status_code == 409
        gate.set()
        assert wait_done(client, rid)["result"]["status"] == "ok"
    finally:
        gate.set()
        service.close()


def test_stale_queued_record_can_rerun(env):
    """上次程式中斷：紀錄檔寫著 queued，但這次執行沒有在處理它 → busy 為 false、可以重跑。"""
    service, client = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    service.records.start_rerun(rid)  # 模擬中斷留下的 queued
    rec = client.get(f"/v1/cases/{rid}").json()
    assert rec["result"]["status"] == "queued" and rec["busy"] is False
    assert client.post(f"/v1/cases/{rid}/reextract").status_code == 202
    assert wait_done(client, rid)["result"]["status"] == "ok"


def test_no_helper_gives_503(env):
    service, client = env
    rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
    helper, service.helper = service.helper, None
    try:
        assert client.post(f"/v1/cases/{rid}/reextract").status_code == 503
    finally:
        service.helper = helper


def test_text_only_backend_reextract_still_ok(tmp_path):
    service, client = make_env(tmp_path, asr_factory=FakeASR)
    try:
        rid = client.post("/v1/cases?wait=true", files=audio()).json()["id"]
        client.post(f"/v1/cases/{rid}/reextract")
        got = wait_done(client, rid)["result"]
        assert got["status"] == "ok" and all("span" not in f for f in got["fields"].values())
    finally:
        service.close()
