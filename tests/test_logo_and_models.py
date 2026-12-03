"""自訂 logo、模型下載、首次啟動精靈的判斷。"""

import io
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models import ModelManager  # noqa: E402
from app.server import DEFAULT_LOGO, create_app  # noqa: E402
from app.service import Service  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from tests.test_server import BASE, PORT, hook  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
EVIL_SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


class FakeModels(ModelManager):
    def __init__(self):
        self.ready = {"small"}
        self.gate = threading.Event()
        super().__init__(checker=lambda n: n in self.ready, downloader=self._dl)

    def _dl(self, name):
        self.gate.wait(5)
        if name == "medium":
            self.ready.add(name)
        else:
            raise OSError("網路中斷")


@pytest.fixture
def env(tmp_path):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄")))
    models = FakeModels()
    service = Service(store, config_hook=hook, models=models)
    client = TestClient(create_app(service, PORT), base_url=BASE)
    yield service, client, models
    service.close()


def logo_file(data, name="logo.png"):
    return {"file": (name, data, "application/octet-stream")}


# ---- logo ----

def test_default_logo(env):
    _s, client, _ = env
    r = client.get("/v1/branding/logo")
    assert r.status_code == 200 and r.content == DEFAULT_LOGO.read_bytes()
    assert "sandbox" in r.headers["content-security-policy"]


def test_png_upload_persists_and_reset(env):
    service, client, _ = env
    assert client.put("/v1/branding/logo", files=logo_file(PNG)).json() == {"custom": True}
    r = client.get("/v1/branding/logo")
    assert r.content == PNG and r.headers["content-type"] == "image/png"
    reopened = SettingsStore(app_dir=service.settings_store.app_dir, secrets=service.settings_store.secrets)
    assert reopened.custom_logo().read_bytes() == PNG  # 重開仍保留
    assert client.delete("/v1/branding/logo").json() == {"custom": False}
    assert client.get("/v1/branding/logo").content == DEFAULT_LOGO.read_bytes()  # 還原微兆


def test_svg_upload_served_sandboxed(env):
    _s, client, _ = env
    assert client.put("/v1/branding/logo", files=logo_file(EVIL_SVG, "x.svg")).status_code == 200
    r = client.get("/v1/branding/logo")
    assert r.headers["content-type"].startswith("image/svg+xml")
    csp = r.headers["content-security-policy"]
    assert "sandbox" in csp and "default-src 'none'" in csp and "script-src" not in csp
    assert r.headers["x-content-type-options"] == "nosniff"


def test_switching_format_replaces_old(env):
    service, client, _ = env
    client.put("/v1/branding/logo", files=logo_file(PNG))
    client.put("/v1/branding/logo", files=logo_file(SVG, "x.svg"))
    files = sorted(p.name for p in service.settings_store.app_dir.glob("logo.*"))
    assert files == ["logo.svg"]


@pytest.mark.parametrize("data, match", [(b"", "沒有收到"), (b"GIF89a....", "PNG 或 SVG"),
                                          (b"\x89PNG\r\n\x1a\n" + b"0" * (1024 * 1024), "1 MB"),
                                          (b"<html><svg></svg></html>", "PNG 或 SVG")],
                         ids=["empty", "gif", "too_big", "html"])  # 預設 id 會用整串資料，超過 Windows 環境變數上限
def test_logo_rejects(env, data, match):
    _s, client, _ = env
    r = client.put("/v1/branding/logo", files=logo_file(data))
    assert r.status_code == 400 and match in r.json()["detail"]


def test_logo_write_blocked_cross_site(env):
    _s, client, _ = env
    r = client.put("/v1/branding/logo", files=logo_file(PNG), headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403


# ---- 模型 ----

def test_models_list_and_download(env):
    service, client, models = env
    states = {m["name"]: m["state"] for m in client.get("/v1/models").json()}
    assert states == {"small": "ready", "medium": "missing", "large-v3-turbo": "missing"}
    assert client.post("/v1/models/medium/download").json()["state"] == "downloading"
    assert client.post("/v1/models/medium/download").json()["state"] == "downloading"  # 不重複下載
    models.gate.set()
    for _ in range(100):
        if models.state("medium") == "ready":
            break
        time.sleep(0.02)
    assert {m["name"]: m["state"] for m in client.get("/v1/models").json()}["medium"] == "ready"
    assert client.post("/v1/models/small/download").json()["state"] == "ready"


def test_model_download_error_reported(env):
    _s, client, models = env
    models.gate.set()
    client.post("/v1/models/large-v3-turbo/download")
    for _ in range(100):
        if models.state("large-v3-turbo").startswith("error"):
            break
        time.sleep(0.02)
    assert "網路中斷" in models.state("large-v3-turbo")


def test_unknown_model_rejected(env):
    _s, client, _ = env
    assert client.post("/v1/models/huge/download").status_code == 400


def test_download_done_warms_up_selected_model(tmp_path):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"), asr={"type": "local", "model": "medium"}))
    warmed = []

    class WarmASR:
        name = "fake"

        def transcribe(self, path, glossary):
            return "x"

        def warm_up(self):
            warmed.append(True)

    import dataclasses
    models = FakeModels()
    service = Service(store, config_hook=lambda c: dataclasses.replace(c, asr=WarmASR()), models=models)
    try:
        models.gate.set()
        service.download_model("medium")
        for _ in range(100):
            if warmed:
                break
            time.sleep(0.02)
        assert warmed  # 下載完的正是選用的模型 → 自動預熱
    finally:
        service.close()


# ---- 首次啟動 ----

def test_first_run_flag_until_settings_saved(tmp_path):
    store = SettingsStore(app_dir=tmp_path / "全新", secrets=FakeSecrets())
    service = Service(store, config_hook=hook, models=FakeModels())
    client = TestClient(create_app(service, PORT), base_url=BASE)
    try:
        assert client.get("/v1/status").json()["first_run"] is True
        view = client.get("/v1/settings").json()
        view["storage_dir"] = str(tmp_path / "紀錄")
        assert client.put("/v1/settings", json=view).status_code == 200
        assert client.get("/v1/status").json()["first_run"] is False
        assert not SettingsStore(app_dir=tmp_path / "全新", secrets=store.secrets).is_first_run()
    finally:
        service.close()
