"""整理後端。內建 GeminiLLM 與 OpenAICompatLLM（涵蓋 Ollama 等地端模型），皆以 httpx 直呼 REST、不裝官方 SDK。

金鑰只放在 HTTP 標頭（Gemini 用 x-goog-api-key，不放網址參數）：網址會出現在連線例外與記錄裡，標頭不會。
所有錯誤訊息、例外鏈與 repr 都不含金鑰。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

import httpx

from .net import open_client


@runtime_checkable
class LLM(Protocol):
    """擴充點：自訂整理後端。回傳模型原始文字，失敗丟例外（VoiceHelper 負責轉成狀態）。"""

    name: str

    def complete(self, prompt: str, timeout: float) -> str: ...


def _post_json(url: str, headers: dict, body: dict, timeout: float, transport: httpx.BaseTransport | None, who: str) -> Any:
    try:
        with open_client(url, timeout, transport) as client:
            resp = client.post(url, headers=headers, json=body)
    except httpx.TimeoutException:
        raise RuntimeError(f"{who}逾時（>{timeout:.0f}s）") from None
    except httpx.HTTPError as error:
        raise RuntimeError(f"{who}連線失敗：{type(error).__name__}") from None
    if resp.status_code != 200:
        raise RuntimeError(f"{who}回應 HTTP {resp.status_code}：{resp.text[:200]}")
    try:
        return resp.json()
    except ValueError:
        raise RuntimeError(f"{who}回應不是 JSON：{resp.text[:200]}") from None


class GeminiLLM:
    """Google Gemini（generativelanguage.googleapis.com v1beta generateContent）。

    請求只有 contents、不設 generationConfig（與先前系統相同，方便對照結果）；金鑰放標頭。
    """

    BASE = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, model: str, api_key: str, transport: httpx.BaseTransport | None = None) -> None:
        if not model or not isinstance(model, str):
            raise ValueError("GeminiLLM：model 必須是模型名稱，例如 gemini-2.5-pro")
        if not api_key:
            raise ValueError("GeminiLLM：缺少金鑰")
        self.model = model
        self._api_key = api_key
        self._transport = transport
        self.name = f"gemini:{model}"

    def __repr__(self) -> str:  # 不印金鑰
        return f"GeminiLLM(model={self.model!r})"

    def complete(self, prompt: str, timeout: float) -> str:
        data = _post_json(
            f"{self.BASE}/models/{self.model}:generateContent",
            {"x-goog-api-key": self._api_key},
            {"contents": [{"parts": [{"text": prompt}]}]},
            timeout,
            self._transport,
            "Gemini ",
        )
        try:
            parts = data["candidates"][0]["content"]["parts"]
            # 思考型模型可能夾帶 thought 段，只取正文
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        except (KeyError, IndexError, TypeError, AttributeError):
            reason = (data.get("promptFeedback") or {}).get("blockReason") if isinstance(data, dict) else None
            raise RuntimeError(f"Gemini 回應沒有內容{f'（被擋：{reason}）' if reason else ''}") from None
        if not text.strip():
            raise RuntimeError("Gemini 回應是空的")
        return text


class OpenAICompatLLM:
    """OpenAI 相容 chat completions（POST {base_url}/chat/completions）；Ollama 用 http://localhost:11434/v1。

    base_url 照 OpenAI 慣例含 /v1。金鑰可省略（Ollama 等地端服務不需要）。
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip().startswith(("http://", "https://")):
            raise ValueError("OpenAICompatLLM：base_url 必須以 http:// 或 https:// 開頭")
        if not model or not isinstance(model, str):
            raise ValueError("OpenAICompatLLM：model 必須是模型名稱")
        self.base_url = base_url.strip().rstrip("/")
        self.model = model
        self._api_key = api_key or None
        self._transport = transport
        self.name = f"openai:{self.base_url}:{model}"

    def __repr__(self) -> str:  # 不印金鑰
        return f"OpenAICompatLLM(base_url={self.base_url!r}, model={self.model!r})"

    def complete(self, prompt: str, timeout: float) -> str:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        data = _post_json(
            f"{self.base_url}/chat/completions",
            headers,
            {"model": self.model, "messages": [{"role": "user", "content": prompt}]},
            timeout,
            self._transport,
            "整理服務",
        )
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise RuntimeError("整理服務回應格式不符（缺 choices[0].message.content）") from None
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("整理服務回應是空的")
        return text
