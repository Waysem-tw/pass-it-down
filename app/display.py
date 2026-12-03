"""視窗大小依螢幕可用區域決定。

原本固定 1280×860：1920×1080 筆電開 125%／150% 縮放後，有效大小只有 1536×864／1280×720，
扣掉工作列放不下，視窗超出螢幕、要拉捲軸。
pywebview 的 width／height 是邏輯像素（它自己乘上縮放），所以這裡回傳邏輯像素。
"""

from __future__ import annotations

PREFERRED = (1280, 860)  # 大螢幕上的大小（與原本相同）
MINIMUM = (900, 600)
RATIO = 0.9  # 佔可用區域的比例，四周留一點邊


def fit_window(work_w: int, work_h: int, preferred: tuple[int, int] = PREFERRED,
               minimum: tuple[int, int] = MINIMUM, ratio: float = RATIO) -> tuple[int, int]:
    """可用區域（邏輯像素）→ 視窗大小：取可用區域的 ratio，上限 preferred，下限 minimum（但不超過可用區域本身）。"""
    w = min(preferred[0], int(work_w * ratio))
    h = min(preferred[1], int(work_h * ratio))
    return max(w, min(minimum[0], work_w)), max(h, min(minimum[1], work_h))


def logical_work_area() -> tuple[int, int] | None:
    """主螢幕扣掉工作列的可用區域（邏輯像素）。取不到回 None，呼叫端用預設大小。

    GetMonitorInfo 的 rcWork 與 GetDpiForMonitor 的 DPI 會一起依行程的 DPI 感知模式變：
    未感知 → 系統已換算好的邏輯座標＋96；有感知 → 實際像素＋實際 DPI。兩種情況相除都得到邏輯像素。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        monitor = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)  # MONITOR_DEFAULTTOPRIMARY
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        dpi_x, dpi_y = ctypes.c_uint(96), ctypes.c_uint(96)
        try:
            ctypes.windll.shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))  # MDT_EFFECTIVE_DPI
        except (AttributeError, OSError):
            pass
        scale = (dpi_x.value or 96) / 96
        r = info.rcWork
        return round((r.right - r.left) / scale), round((r.bottom - r.top) / scale)
    except Exception:  # 非 Windows 或 API 失敗：不讓視窗大小擋住啟動
        return None
