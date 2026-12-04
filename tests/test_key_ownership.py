"""金鑰只送給它所屬的服務。用假金鑰庫與本機假服務，不碰真的 Windows 認證管理員、不連外網。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app.server import create_app
from app.service import Service
from app.settings import Settings, SettingsStore, service_of
from tests.test_settings import FakeSecrets

GEMINI = {"type": "gemini", "model": "gemini-2.5-pro"}
KEY = "AIza-FAKE-GEMINI"


def openai(url="http://127.0.0.1:9/v1", **extra):
    return {"type": "openai", "base_url": url, "model": "m", **extra}


@pytest.fixture
def store(tmp_path):
    return SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())


def sent_key(store, **settings):
    """存檔後組出的設定會帶哪把金鑰（None＝不帶）。"""
    slot = next(iter(settings))
    store.save(Settings(**settings))
    return getattr(store.to_config(store.load()), slot).get("api_key")


# ---- 同一個服務的判斷 ----

@pytest.mark.parametrize("spec, expected", [
    (GEMINI, "gemini"),
    (openai("http://localhost:11434/v1"), "http://localhost:11434"),
    (openai("HTTPS://API.Example.com:443/v1/"), "https://api.example.com"),  # 預設埠號省略，與瀏覽器的 origin 相同
    (openai("http://[::1]:8000/v1"), "http://[::1]:8000"),
    (openai("http://localhost\\@evil.example.com/v1"), "http://evil.example.com"),  # 以實際會連的主機為準
    (openai("localhost:11434"), None), (openai(""), None), (openai("http://"), None),
    ({"type": "local", "model": "small"}, None), (None, None),
])
def test_service_of(spec, expected):
    assert service_of(spec) == expected


# ---- 換服務不送舊金鑰 ----

def test_gemini_key_not_sent_to_another_service_and_survives_switching_back(store):
    assert sent_key(store, llm={**GEMINI, "api_key": KEY}) == KEY
    assert sent_key(store, llm=openai()) is None
    store.save(Settings(llm=None))  # 中間先切「暫不設定」
    assert sent_key(store, llm=openai()) is None
    assert sent_key(store, llm=GEMINI) == KEY  # 換回來不必重貼


@pytest.mark.parametrize("slot", ["llm", "asr"])
@pytest.mark.parametrize("url, sent", [
    ("https://a.example.com/v2", True),      # 只改路徑
    ("https://b.example.com/v1", False),     # 主機
    ("https://a.example.com:8443/v1", False),  # 埠號
    ("http://a.example.com/v1", False),      # https 改 http
])
def test_openai_key_follows_protocol_host_port(store, slot, url, sent):
    assert sent_key(store, **{slot: openai("https://a.example.com/v1", api_key="K1")}) == "K1"
    assert sent_key(store, **{slot: {**openai(url), "model": "other"}}) == ("K1" if sent else None)


def test_new_key_replaces_old_owner(store):
    sent_key(store, llm={**GEMINI, "api_key": KEY})
    assert sent_key(store, llm=openai(api_key="K2")) == "K2"
    assert sent_key(store, llm=GEMINI) is None  # 只存一把


def test_key_with_bad_address_is_rejected_without_changing_anything(store):
    sent_key(store, llm={**GEMINI, "api_key": KEY})
    before = store.path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="服務位址不正確"):
        store.save(Settings(llm=openai("localhost:11434", api_key="K2")))
    assert store.path.read_text(encoding="utf-8") == before and store.stored_key("llm").value == KEY


# ---- 0.1.0 存的金鑰（沒有所屬紀錄）----

def old_store(tmp_path, llm, asr=None):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(llm=llm, asr=asr or Settings().asr, storage_dir=str(tmp_path / "紀錄")))
    store.secrets.set("llm", "OLD-KEY")
    return store


def restart(store):
    """模擬更新後啟動，回傳整理服務實際拿到的金鑰。"""
    configs = []
    Service(store, config_hook=lambda c: configs.append(c) or c).close()
    return configs[0].llm.get("api_key") if configs[0].llm else None


def test_old_key_kept_when_gemini_selected(tmp_path):
    store = old_store(tmp_path, GEMINI)
    assert restart(store) == "OLD-KEY" and restart(store) == "OLD-KEY"


@pytest.mark.parametrize("llm", [openai(), None], ids=["OpenAI 相容", "暫不設定"])
def test_old_key_of_unknown_owner_is_never_sent(tmp_path, llm):
    store = old_store(tmp_path, llm)
    assert restart(store) is None
    view = store.public_view(store.load())
    assert view["llm_key_set"] is True and view["llm_key_for"] == ""  # 仍可清除，畫面請使用者重貼
    for other in (openai(), GEMINI):  # 之後換到哪個服務都不送，重新啟動也不會改認
        assert sent_key(store, llm=other) is None
        assert restart(store) is None


def test_secrets_failure_does_not_block_startup(tmp_path, capsys):
    store = old_store(tmp_path, GEMINI)

    def refuse(slot, value):
        raise OSError("拒絕 OLD-KEY")
    store.secrets.set = refuse
    assert restart(store) is None
    assert "OLD-KEY" not in "".join(capsys.readouterr())


# ---- 走完整流程：假服務實際收到什麼 ----

def test_end_to_end_no_authorization_header(tmp_path):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.headers.get("Authorization"))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            out = json.dumps({"choices": [{"message": {"content": "{}"}}], "text": "主軸異音"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}/v1"
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"), asr=openai(url)))
    service = Service(store)
    client = TestClient(create_app(service, 8700), base_url="http://127.0.0.1:8700")
    try:
        view = client.get("/v1/settings").json()
        view = client.put("/v1/settings", json={**view, "llm": {**GEMINI, "api_key": KEY}}).json()
        assert view["llm_key_for"] == "gemini" and KEY not in json.dumps(view)
        view = client.put("/v1/settings", json={**view, "llm": openai(url)}).json()
        assert view["config_error"] is None and view["llm_key_for"] == "gemini"
        r = client.post("/v1/cases?wait=true", files={"file": ("a.wav", b"RIFF", "audio/wav")})
        assert r.status_code == 200
        assert seen == [None, None]  # 轉錄、整理各一次，都沒有金鑰
        seen.clear()
        client.put("/v1/settings", json={**view, "llm": openai(url, api_key="LOCAL")})
        client.post("/v1/cases?wait=true", files={"file": ("a.wav", b"RIFF", "audio/wav")})
        assert seen == [None, "Bearer LOCAL"]
    finally:
        service.close()
        httpd.shutdown()
        httpd.server_close()
