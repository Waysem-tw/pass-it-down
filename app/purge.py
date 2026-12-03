"""解除安裝時清除設定與金鑰。

解除安裝時按「是」，由解除安裝程式呼叫 `PassItDown.exe --purge-user-data`。
- 刪認證管理員裡的金鑰（整理、轉錄兩個位置）
- 只刪設定資料夾裡**本程式自己產生的檔案**（白名單），刪完資料夾空了才移除資料夾；
  不整個資料夾砍掉——使用者可能把紀錄存放位置或監看資料夾設在裡面，錄音紀錄一律不刪
- 上一層 `Waysem` 資料夾也只在空了才移除（之後可能有其他微兆產品）
"""

from __future__ import annotations

from pathlib import Path

from app.settings import SLOTS, SettingsStore

OWN_FILES = ("settings.json", "templates.json", "logo.png", "logo.svg", "app.log")


def purge_user_data(store: SettingsStore) -> list[str]:
    """回傳沒刪掉的項目說明（空清單＝全部清乾淨）。任何一步失敗都繼續做下一步。"""
    left: list[str] = []
    for slot in SLOTS:
        try:
            store.delete_key(slot)
        except Exception as exc:  # 認證管理員拒絕等：記下來，不中斷
            left.append(f"金鑰 {slot}：{exc}")
    folder: Path = store.app_dir
    for name in OWN_FILES:
        for path in (folder / name, folder / f"{name}.tmp"):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                left.append(f"{path.name}：{exc}")
    for d in (folder, folder.parent if folder.parent.name == "Waysem" else None):
        if d is None or not d.is_dir():
            continue
        if any(d.iterdir()):
            left.append(f"{d} 還有其他檔案，保留資料夾")
            break
        try:
            d.rmdir()
        except OSError as exc:
            left.append(f"{d}：{exc}")
            break
    return left
