"""GeminiLLM／OpenAICompatLLM（以 httpx.MockTransport 模擬，不連網）。"""

import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from voice_core import LLM  # noqa: E402
from voice_core.llm import GeminiLLM, OpenAICompatLLM  # noqa: E402

SECRET = "AIza-test-SECRET-xyz"


def _gemini(handler):
    return GeminiLLM("gemini-2.5-pro", SECRET, transport=httpx.MockTransport(handler))


def _compat(handler, key=SECRET):
    return OpenAICompatLLM("http://localhost:11434/v1/", "qwen2.5", api_key=key, transport=httpx.MockTransport(handler))


def _assert_no_secret(exc_info, llm):
    assert SECRET not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert SECRET not in repr(llm)


# ---- Gemini ----

def test_gemini_request_shape_and_key_in_header_not_url():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["key"] = req.headers.get("x-goog-api-key")
        seen["body"] = json.loads(req.read())
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}]})

    llm = _gemini(handler)
    assert llm.complete("提示詞", 30) == '{"a": 1}'
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent"
    assert SECRET not in seen["url"]  # 金鑰不放網址
    assert seen["key"] == SECRET
    assert seen["body"] == {"contents": [{"parts": [{"text": "提示詞"}]}]}
    assert llm.name == "gemini:gemini-2.5-pro"
    assert isinstance(llm, LLM)


def test_gemini_skips_thought_parts():
    body = {"candidates": [{"content": {"parts": [{"text": "思考中", "thought": True}, {"text": "正文"}]}}]}
    assert _gemini(lambda r: httpx.Response(200, json=body)).complete("x", 30) == "正文"


@pytest.mark.parametrize(
    "status, body, match",
    [
        (400, {"error": {"code": 400, "message": "API key not valid"}}, "HTTP 400"),
        (429, {"error": {"code": 429, "message": "quota"}}, "HTTP 429"),
        (200, {"promptFeedback": {"blockReason": "SAFETY"}}, "被擋：SAFETY"),
        (200, {"candidates": [{"content": {"parts": [{"text": "  "}]}}]}, "空的"),
    ],
)
def test_gemini_errors_without_secret(status, body, match):
    llm = _gemini(lambda r: httpx.Response(status, json=body))
    with pytest.raises(RuntimeError, match=match) as e:
        llm.complete("x", 30)
    _assert_no_secret(e, llm)


def test_gemini_connection_and_timeout_errors_without_secret():
    def refuse(req):
        raise httpx.ConnectError("refused", request=req)

    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)

    for handler, match in ((refuse, "連線失敗"), (slow, "逾時")):
        llm = _gemini(handler)
        with pytest.raises(RuntimeError, match=match) as e:
            llm.complete("x", 5)
        _assert_no_secret(e, llm)


def test_gemini_requires_key():
    with pytest.raises(ValueError):
        GeminiLLM("gemini-2.5-pro", "")


# ---- OpenAI 相容 ----

def test_compat_request_and_response():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = json.loads(req.read())
        return httpx.Response(200, json={"choices": [{"message": {"content": "回答"}}]})

    llm = _compat(handler)
    assert llm.complete("提示詞", 30) == "回答"
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    assert seen["auth"] == f"Bearer {SECRET}"
    assert seen["body"] == {"model": "qwen2.5", "messages": [{"role": "user", "content": "提示詞"}]}
    assert llm.name == "openai:http://localhost:11434/v1:qwen2.5"
    assert isinstance(llm, LLM)


def test_compat_without_key_sends_no_auth():
    seen = {}

    def handler(req):
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    _compat(handler, key=None).complete("x", 30)
    assert seen["auth"] is None


@pytest.mark.parametrize(
    "status, body, match",
    [
        (401, {"error": "bad key"}, "HTTP 401"),
        (200, {"result": "x"}, "格式不符"),
        (200, {"choices": [{"message": {"content": ""}}]}, "空的"),
    ],
)
def test_compat_errors_without_secret(status, body, match):
    llm = _compat(lambda r: httpx.Response(status, json=body))
    with pytest.raises(RuntimeError, match=match) as e:
        llm.complete("x", 30)
    _assert_no_secret(e, llm)


def test_compat_non_json_response():
    with pytest.raises(RuntimeError, match="不是 JSON"):
        _compat(lambda r: httpx.Response(200, text="<html>")).complete("x", 30)


def test_compat_rejects_bad_base_url():
    with pytest.raises(ValueError):
        OpenAICompatLLM("localhost:11434", "m")
