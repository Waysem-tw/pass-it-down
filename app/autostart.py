"""開機自動啟動：寫 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run（預設不開）。

只寫目前使用者的機碼，不需要系統管理員權限。啟動指令帶 --hidden：開機時只出現在系統匣、不跳視窗。
打包成 exe 後 sys.executable 就是程式本身；開發時用 pythonw.exe（沒有主控台視窗）跑 app/main.py。
key_path 可指定，測試用另一個機碼，不動到使用者真正的開機啟動項。
"""

from __future__ import annotations

import sys
import winreg
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "WaysemPassItDown"
LEGACY_VALUE_NAME = "WaysemVoiceHelper"  # 改名前的名稱；舊版留下的由 remove_legacy() 清掉


def remove_legacy(key_path: str = RUN_KEY) -> bool:
    """刪掉舊版名稱的開機啟動項（指向已改名的舊 exe）。回傳原本是否存在；是否開機啟動改由設定檔決定。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, LEGACY_VALUE_NAME)
            return True
    except FileNotFoundError:
        return False


def launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --hidden'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.is_file() else Path(sys.executable)
    main = Path(__file__).resolve().parent / "main.py"
    return f'"{exe}" "{main}" --hidden'


def is_enabled(key_path: str = RUN_KEY) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            winreg.QueryValueEx(key, VALUE_NAME)
            return True
    except FileNotFoundError:
        return False


def set_enabled(enabled: bool, key_path: str = RUN_KEY) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
