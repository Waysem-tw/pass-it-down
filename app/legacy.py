"""舊版名稱（VoiceHelper）的資料搬遷。

新版第一次啟動時（拿到單一執行鎖之後、讀設定之前）呼叫一次：
- 設定資料夾：%APPDATA%\\Waysem\\VoiceHelper → %APPDATA%\\Waysem\\PassItDown（新的還不存在才搬，整個資料夾改名）
- 金鑰：認證管理員 Waysem.VoiceHelper → Waysem.PassItDown（新的沒有才複製），舊的刪掉
開機啟動項的舊名稱由 autostart.remove_legacy() 清，是否開機啟動照搬過來的設定檔重新寫。
任何一步失敗都不擋啟動，只回報說明（寫進 app.log）。
"""

from __future__ import annotations

import os
from pathlib import Path

from app.settings import SLOTS, Secrets

LEGACY_APP_DIR_NAME = "VoiceHelper"
LEGACY_KEYRING_SERVICE = "Waysem.VoiceHelper"


def migrate_legacy(new_dir: Path, new_secrets: Secrets, old_secrets: Secrets) -> list[str]:
    """回傳做了什麼／哪裡失敗的說明；沒有舊資料回空清單。"""
    notes: list[str] = []
    old_dir = new_dir.parent / LEGACY_APP_DIR_NAME
    if old_dir.is_dir() and not new_dir.exists():
        try:
            os.replace(old_dir, new_dir)
            notes.append(f"設定資料夾已搬到 {new_dir}")
        except OSError as exc:
            notes.append(f"設定資料夾搬遷失敗（{exc}），沿用新資料夾、舊的保留在 {old_dir}")
    for slot in SLOTS:
        try:
            value = old_secrets.get(slot)
            if not value:
                continue
            if not new_secrets.get(slot):
                new_secrets.set(slot, value)
            old_secrets.delete(slot)
            notes.append(f"金鑰 {slot} 已搬到新名稱")
        except Exception as exc:  # 認證管理員拒絕等：不擋啟動
            notes.append(f"金鑰 {slot} 搬遷失敗：{exc}")
    return notes
