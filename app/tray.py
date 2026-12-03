"""系統匣選單。pystray 在自己的執行緒跑，視窗在主執行緒。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pystray
from PIL import Image

ICON = Path(__file__).resolve().parent / "ui" / "assets" / "tray.png"


def build_tray(open_main: Callable[[], None], open_settings: Callable[[], None],
               autostart_checked: Callable[[], bool], toggle_autostart: Callable[[], None],
               quit_app: Callable[[], None]) -> pystray.Icon:
    menu = pystray.Menu(
        pystray.MenuItem("開啟主畫面", lambda icon, item: open_main(), default=True),  # 雙擊系統匣圖示也開主畫面
        pystray.MenuItem("設定", lambda icon, item: open_settings()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("開機自動啟動", lambda icon, item: toggle_autostart(),
                         checked=lambda item: autostart_checked()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("結束", lambda icon, item: quit_app()),
    )
    return pystray.Icon("WaysemPassItDown", Image.open(ICON), "傳下去", menu)
