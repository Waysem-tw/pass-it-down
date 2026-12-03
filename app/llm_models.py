"""地端模型清單：代查 OpenAI 相容服務的 `GET {base_url}/models`。

用 OpenAI 相容標準網址，不用 Ollama 專屬的 /api/tags——LM Studio、vLLM、llama.cpp 等地端服務都適用。
外洩防護（只查地端，不讓金鑰或內網位址送到外部）：
  - 只查地端位址：localhost、*.local、::1、127/8、10/8、192.168/16、172.16/12（與設定頁 isLocalHost 同一套）
  - 主機名稱不做 DNS 解析：公司內網自訂名稱也視為非地端、不查（寧可少查）
  - 不跟隨轉址、不走環境變數的代理伺服器：避免被轉去外網
  - 只用呼叫端帶來的金鑰，不讀認證管理員已存的金鑰（同一位置可能存的是 Gemini 金鑰）
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

import httpx

TIMEOUT = 5.0
_PRIVATE_V4 = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12")]


class NotLocalError(ValueError):
    """位址不是地端：不查詢。"""


class LookupFailed(RuntimeError):
    """地端服務查不到模型清單；訊息給使用者看，不含金鑰。"""


def is_local_url(url: str) -> bool:
    try:
        parts = urlsplit(str(url).strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False  # 其他主機名稱一律當非地端，不解析 DNS
    if ip.version == 6:
        return ip.is_loopback
    return any(ip in net for net in _PRIVATE_V4)


def list_models(base_url: str, api_key: str | None = None, transport: httpx.BaseTransport | None = None) -> list[str]:
    """回傳模型名稱（排序、去重）。非地端位址丟 NotLocalError，且不發出任何連線。"""
    if not is_local_url(base_url):
        raise NotLocalError("只查詢地端位址（這台電腦或工廠內網），雲端位址請手動輸入模型名稱")
    url = str(base_url).strip().rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key.strip()}"} if api_key and api_key.strip() else {}
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False, transport=transport) as client:
            resp = client.get(url, headers=headers)
    # 訊息會接在設定頁一行提示後面，保持簡短
    except httpx.TimeoutException:
        raise LookupFailed("服務沒有回應") from None
    except httpx.HTTPError:
        raise LookupFailed("連不上服務") from None
    if resp.is_redirect:
        raise LookupFailed("服務要求轉址，已停止以免連到外部")
    if resp.status_code in (401, 403):
        raise LookupFailed("需要金鑰，填入後按重新整理")
    if resp.status_code != 200:
        raise LookupFailed(f"HTTP {resp.status_code}")
    try:
        data = resp.json()["data"]
        return sorted({m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]})
    except (ValueError, KeyError, TypeError):
        raise LookupFailed("回應格式不是 OpenAI 相容的模型清單") from None
