"""地端位址直連、不走代理；非地端維持 httpx 預設。用本機假服務與假代理，不連外網。"""

import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from voice_core import is_local_url
from voice_core.asr import OpenAITranscriber
from voice_core.llm import OpenAICompatLLM
from voice_core.net import open_client

PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


class Server:
    def __init__(self):
        hits = self.hits = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                hits.append((self.path, body))
                out = json.dumps({"choices": [{"message": {"content": "好"}}], "text": "好"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture
def service():
    s = Server()
    yield s
    s.httpd.shutdown()
    s.httpd.server_close()


@pytest.fixture(params=["環境變數", "Windows 系統代理"])
def proxy(request, monkeypatch):
    s = Server()
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    if request.param == "環境變數":
        monkeypatch.setenv("HTTP_PROXY", s.url)
    else:  # httpx 讀系統代理的入口；模擬登錄檔回傳值，不動本機設定
        monkeypatch.setattr("httpx._utils.getproxies", lambda: {"http": s.url})
    yield s
    s.httpd.shutdown()
    s.httpd.server_close()


def test_local_transcript_bypasses_proxy(service, proxy):
    assert OpenAICompatLLM(service.url + "/v1", "m").complete("逐字稿", 5) == "好"
    assert len(service.hits) == 1 and proxy.hits == []


def test_local_audio_bypasses_proxy(service, proxy, tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"AUDIO")
    assert OpenAITranscriber(service.url + "/v1").transcribe(str(audio), []) == "好"
    assert len(service.hits) == 1 and b"AUDIO" in service.hits[0][1] and proxy.hits == []


def test_remote_still_uses_proxy(proxy, tmp_path):
    """需要代理才能上網的公司仍連得到雲端（.invalid 不存在，只有經過代理才會成功）。"""
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"AUDIO")
    assert OpenAICompatLLM("http://cloud.invalid/v1", "m").complete("x", 5) == "好"
    assert OpenAITranscriber("http://cloud.invalid/v1").transcribe(str(audio), []) == "好"
    assert [path for path, _ in proxy.hits] == ["http://cloud.invalid/v1/chat/completions",
                                                "http://cloud.invalid/v1/audio/transcriptions"]


def test_local_client_still_honours_custom_ca(monkeypatch, tmp_path):
    """只關代理：自訂憑證設定仍有作用（指到壞的憑證檔，還沒連線就會失敗）。"""
    open_client("https://127.0.0.1/v1", 1).close()  # 沒有自訂憑證時建得起來
    bad = tmp_path / "ca.pem"
    bad.write_text("not a certificate", encoding="utf-8")
    monkeypatch.setenv("SSL_CERT_FILE", str(bad))
    with pytest.raises(ssl.SSLError):
        open_client("https://127.0.0.1/v1", 1)


@pytest.mark.parametrize("url, local", [
    ("http://localhost:11434/v1", True), ("http://192.168.1.20/v1", True), ("http://[::1]:1/v1", True),
    ("http://box.local/v1", True), ("https://api.openai.com/v1", False), ("http://ai-server:8000/v1", False),
    ("http://localhost.evil.com/v1", False), ("ftp://127.0.0.1", False), ("", False), (None, False),
])
def test_is_local_url(url, local):
    assert is_local_url(url) is local
