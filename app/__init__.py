"""「傳下去」（PassItDown）產品殼：設定、紀錄庫、監看資料夾、本機 API、介面、系統匣。轉錄與整理邏輯一律呼叫 voice-core。

voice-core 的來源：
  - 已安裝（pip install ./voice-core、打包後的程式）→ 直接用
  - 沒安裝 → 往上層找 voice-core 資料夾（原始碼下載下來就在專案根目錄），不寫死路徑
"""

import sys
from pathlib import Path

try:
    import voice_core  # noqa: F401
except ImportError:
    for _base in Path(__file__).resolve().parents[1:]:
        _found = next((p for p in (_base / "voice-core", _base / "Functions" / "voice-core") if (p / "voice_core").is_dir()), None)
        if _found:
            sys.path.insert(0, str(_found))
            break
