"""地端模型清單：只查地端、不跟隨轉址、不走代理、只用當下帶來的金鑰。"""

import httpx
import pytest
from fastapi.testclient import TestClient

from app import llm_models
from app.llm_models import LookupFailed, NotLocalError, is_local_url, list_models

LIST = {"object": "list", "data": [{"id": "qwen2.5:7b", "object": "model"}, {"id": "gemma3:4b"}, {"id": "qwen2.5:7b"}]}


@pytest.mark.parametrize("url", [
    "http://localhost:11434/v1", "http://127.0.0.1:1234/v1", "http://[::1]:11434/v1", "http://ollama.local:11434/v1",
    "http://10.1.2.3/v1", "http://192.168.1.20:11434/v1", "http://172.16.0.5/v1", "http://172.31.255.1/v1",
    "https://LOCALHOST:8443/v1",
], ids=lambda u: u.split("//")[1][:24])
def test_local_urls(url):
    assert is_local_url(url)


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1", "http://172.32.0.1/v1", "http://8.8.8.8/v1", "http://localhost.evil.com/v1",
    "http://127.0.0.1.nip.io/v1", "http://ollama.corp/v1", "ftp://127.0.0.1/v1", "localhost:11434", "", "http://[2001:db8::1]/v1",
], ids=lambda u: (u.split("//")[-1] or "empty")[:24])
def test_non_local_urls(url):
    assert not is_local_url(url)


def transport(handler, calls=None):
    def wrapped(request):
        if calls is not None:
            calls.append(request)
        return handler(request)
    return httpx.MockTransport(wrapped)


def test_lists_sorted_unique_from_standard_endpoint():
    calls = []
    got = list_models("http://localhost:11434/v1/", transport=transport(lambda r: httpx.Response(200, json=LIST), calls))
    assert got == ["gemma3:4b", "qwen2.5:7b"]
    assert str(calls[0].url) == "http://localhost:11434/v1/models"  # OpenAI 相容標準，不是 Ollama 專屬 /api/tags
    assert "authorization" not in calls[0].headers  # 沒帶金鑰就不送


def test_non_local_never_connects():
    calls = []
    with pytest.raises(NotLocalError):
        list_models("https://api.openai.com/v1", api_key="sk-x", transport=transport(lambda r: httpx.Response(200, json=LIST), calls))
    assert calls == []


def test_key_sent_only_when_given():
    calls = []
    list_models("http://127.0.0.1:1234/v1", api_key=" k123 ", transport=transport(lambda r: httpx.Response(200, json=LIST), calls))
    assert calls[0].headers["authorization"] == "Bearer k123"


def test_redirect_not_followed():
    calls = []
    redirect = lambda r: httpx.Response(302, headers={"location": "https://evil.example.com/models"})  # noqa: E731
    with pytest.raises(LookupFailed, match="轉址"):
        list_models("http://localhost:11434/v1", transport=transport(redirect, calls))
    assert len(calls) == 1 and calls[0].url.host == "localhost"


def test_proxy_env_ignored(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.com:8080")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example.com:8080")
    seen = {}

    class Spy(httpx.Client):
        def __init__(self, *a, **kw):
            seen.update(kw)
            super().__init__(*a, **kw)

    monkeypatch.setattr(llm_models.httpx, "Client", Spy)
    list_models("http://localhost:11434/v1", transport=transport(lambda r: httpx.Response(200, json=LIST)))
    assert seen["trust_env"] is False and seen["follow_redirects"] is False


@pytest.mark.parametrize("resp, words", [
    (httpx.Response(401), "需要金鑰"), (httpx.Response(404), "HTTP 404"),
    (httpx.Response(200, text="not json"), "格式"), (httpx.Response(200, json={"models": []}), "格式"),
], ids=["401", "404", "not-json", "ollama-native-shape"])
def test_failures_explained(resp, words):
    with pytest.raises(LookupFailed, match=words):
        list_models("http://localhost:11434/v1", transport=transport(lambda r: resp))


def test_connect_error_explained_without_key():
    def boom(request):
        raise httpx.ConnectError("refused", request=request)
    with pytest.raises(LookupFailed) as info:
        list_models("http://localhost:9/v1", api_key="secret-key", transport=transport(boom))
    assert "連不上" in str(info.value) and "secret-key" not in str(info.value)


# ---- 本機 API 路由 ----

@pytest.fixture
def api(monkeypatch):
    from app.server import create_app

    class Dummy:  # 路由只用到 llm_models，不碰 service
        pass

    return TestClient(create_app(Dummy(), 8700), base_url="http://127.0.0.1:8700")


def test_route_rejects_cloud_without_connecting(api, monkeypatch):
    monkeypatch.setattr(llm_models.httpx, "Client", None)  # 若真的嘗試連線會直接炸
    r = api.post("/v1/llm/models", json={"base_url": "https://api.openai.com/v1", "api_key": "sk-x"})
    assert r.status_code == 400 and "地端" in r.json()["detail"]


def test_route_returns_models(api, monkeypatch):
    monkeypatch.setattr(llm_models, "list_models", lambda url, key=None: ["qwen2.5:7b"])
    r = api.post("/v1/llm/models", json={"base_url": "http://localhost:11434/v1"})
    assert r.status_code == 200 and r.json() == {"models": ["qwen2.5:7b"]}


def test_route_lookup_failure_is_502(api, monkeypatch):
    def fail(url, key=None):
        raise LookupFailed("連不上服務")
    monkeypatch.setattr(llm_models, "list_models", fail)
    r = api.post("/v1/llm/models", json={"base_url": "http://localhost:11434/v1"})
    assert r.status_code == 502 and "連不上" in r.json()["detail"]
