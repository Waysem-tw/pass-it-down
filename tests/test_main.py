"""開機自動啟動（測試專用機碼，不動真正的 Run）、設定套用通知、進入點只開一份。"""

import dataclasses
import json
import subprocess
import sys
import time
import urllib.request
import winreg
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from app import autostart  # noqa: E402
from app.service import Service  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from tests.test_server import hook  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402

TEST_KEY = r"Software\Waysem\PassItDownTest\Run"


@pytest.fixture
def test_key():
    yield TEST_KEY
    # 由內而外刪；DeleteKey 遇到還有子機碼的機碼會失敗，所以上層若另有東西不會被誤刪
    for path in (TEST_KEY, r"Software\Waysem\PassItDownTest", r"Software\Waysem"):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            pass


def test_autostart_set_and_clear(test_key):
    assert not autostart.is_enabled(test_key)
    autostart.set_enabled(True, test_key)
    assert autostart.is_enabled(test_key)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_key) as key:
        value, _ = winreg.QueryValueEx(key, autostart.VALUE_NAME)
    assert value.endswith("--hidden") and "main.py" in value and "pythonw.exe" in value.lower()
    autostart.set_enabled(False, test_key)
    assert not autostart.is_enabled(test_key)
    autostart.set_enabled(False, test_key)  # 重複關閉不出錯


def test_real_run_key_untouched_by_tests():
    # 只確認讀取正常；測試從不寫真正的 Run 機碼
    assert isinstance(autostart.is_enabled(), bool)


def test_on_applied_listener(tmp_path):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄")))
    service = Service(store, config_hook=hook)
    seen = []
    service.on_applied.append(lambda s: seen.append(s.autostart))
    try:
        service.apply_settings(dataclasses.replace(service.settings, autostart=True))
        assert seen == [True]

        def broken(_s):
            raise OSError("寫入登錄被擋")

        service.on_applied.append(broken)
        error = service.apply_settings(dataclasses.replace(service.settings, autostart=False))
        assert "寫入登錄被擋" in error and service.settings.autostart is False  # 設定本身仍生效
    finally:
        service.close()


def test_main_without_console_pythonw(tmp_path):
    """pythonw（開機自動啟動、打包版同理）沒有主控台：stdout／stderr 為 None 時 API 仍要起得來，並寫 app.log。"""
    port = 8717
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"), port=port))
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    proc = subprocess.Popen([str(pythonw), str(PROJECT / "app" / "main.py"), "--no-window", "--app-dir", str(tmp_path / "設定")])
    try:
        ok = False
        for _ in range(150):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/status", timeout=1) as r:
                    ok = r.status == 200
                break
            except OSError:
                time.sleep(0.1)
        assert ok, "沒有主控台時 API 沒起來"
        log = (tmp_path / "設定" / "app.log").read_text(encoding="utf-8")
        assert "啟動" in log and "已啟動" in log
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_main_starts_and_single_instance(tmp_path):
    port = 8714
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"), port=port))
    cmd = [sys.executable, str(PROJECT / "app" / "main.py"), "--no-window", "--app-dir", str(tmp_path / "設定")]
    first = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        status = None
        for _ in range(150):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/status", timeout=1) as r:
                    status = json.loads(r.read())
                break
            except OSError:
                time.sleep(0.1)
        assert status is not None and status["first_run"] is False
        second = subprocess.run(cmd, capture_output=True, timeout=30)
        assert second.returncode == 1  # 第一份是 --no-window、沒有視窗可叫 → 退回提示
        assert "已經在執行中" in second.stderr.decode("utf-8", errors="replace")
        boot = subprocess.run(cmd[:2] + ["--hidden", "--app-dir", str(tmp_path / "設定")], capture_output=True, timeout=30)
        assert boot.returncode == 0  # 開機自動啟動遇到已在執行：安靜結束、不跳提示
        assert "已經在執行中" not in boot.stderr.decode("utf-8", errors="replace")
    finally:
        first.terminate()
        first.wait(timeout=10)


# ---- 再開一次時把執行中那份的主畫面帶到最前面 ----

def _client(tmp_path, on_show):
    from fastapi.testclient import TestClient

    from app.server import create_app
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄")))
    service = Service(store, config_hook=hook)
    return TestClient(create_app(service, 8700, on_show), base_url="http://127.0.0.1:8700"), service


def test_app_show_route(tmp_path):
    calls = []
    client, service = _client(tmp_path, lambda: calls.append(1) or True)
    try:
        assert client.post("/v1/app/show").status_code == 200 and calls == [1]
        evil = client.post("/v1/app/show", headers={"Origin": "http://evil.example.com"})
        assert evil.status_code == 403 and calls == [1]  # 別的網站叫不動
    finally:
        service.close()


@pytest.mark.parametrize("on_show", [None, lambda: False], ids=["no-window", "window-not-ready"])
def test_app_show_route_without_window(tmp_path, on_show):
    client, service = _client(tmp_path, on_show)
    try:
        assert client.post("/v1/app/show").status_code == 409
    finally:
        service.close()


def test_ask_running_instance_to_show():
    import http.server
    import threading

    from app.main import ask_running_instance_to_show

    class Ok(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200 if self.path == "/v1/app/show" else 404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ok)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert ask_running_instance_to_show(srv.server_port) is True
    finally:
        srv.shutdown()
    assert ask_running_instance_to_show(srv.server_port, timeout=1) is False  # 沒人在聽 → 退回提示
