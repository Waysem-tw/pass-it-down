"""測試一律不碰本機真的 Windows 認證管理員。

有些測試會把主程式當成獨立程序啟動，假金鑰庫傳不進去；主程式啟動時會替沒有所屬紀錄的金鑰補記歸屬，
用真的認證管理員就會改到開發者自己的金鑰。環境變數會傳給子程序，所以在這裡換成空的後端。
"""

import os

os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"

import pytest  # noqa: E402


def _real_entries():
    try:
        import win32cred
        return sorted((c["TargetName"], str(c["LastWritten"])) for c in win32cred.CredEnumerate(None, 0) if "Waysem" in c["TargetName"])
    except Exception:  # 沒有 pywin32、或認證管理員是空的
        return []


@pytest.fixture(scope="session", autouse=True)
def real_credentials_untouched():
    """整輪測試前後，真的認證管理員裡本產品的項目（含最後寫入時間）必須相同。"""
    before = _real_entries()
    yield
    assert _real_entries() == before, "測試改到了本機真的認證管理員"
