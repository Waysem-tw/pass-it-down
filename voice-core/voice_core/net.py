"""連線規則：地端位址一律直連，不經過代理伺服器。

httpx 預設會採用環境變數的代理，沒有就採用 Windows 系統代理，而且不讀 Windows 的「略過本機位址」清單——
連 127.0.0.1 都會送到代理。地端服務的前提是資料不離開這台電腦或內網，所以地端位址要明確關掉代理；
其他位址維持 httpx 預設，需要代理才能上網的公司仍連得到雲端服務。
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

import httpx

_PRIVATE_V4 = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12")]


def is_local_url(url: str) -> bool:
    """這個網址是不是地端（這台電腦或內網）。

    算地端：localhost、*.local、::1、127/8、10/8、192.168/16、172.16/12。
    其他主機名稱一律不算，不解析 DNS（公司內網的自訂名稱也不算）。
    """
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
        return False
    if ip.version == 6:
        return ip.is_loopback
    return any(ip in net for net in _PRIVATE_V4)


def open_client(url: str, timeout: float, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """建一個要連到 url 的 httpx.Client。transport 給測試注入用。

    關代理用「自帶傳輸層」而不是 trust_env=False：後者會連 SSL_CERT_FILE 一起忽略，
    內網 https 用公司憑證的服務會連不上。
    """
    if transport is None and is_local_url(url):
        transport = httpx.HTTPTransport()
    return httpx.Client(timeout=timeout, transport=transport)
