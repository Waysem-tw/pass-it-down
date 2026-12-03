"""視窗大小依螢幕可用區域決定。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.display import fit_window, logical_work_area  # noqa: E402


def test_large_screen_keeps_preferred_size():
    assert fit_window(1920, 1032) == (1280, 860)  # 1920×1080 100%，扣工作列 48


def test_laptop_125_percent_fits_inside_work_area():
    w, h = fit_window(1536, 816)  # 1920×1080 筆電 125%
    assert (w, h) == (1280, 734) and h < 816


def test_laptop_150_percent_fits_inside_work_area():
    w, h = fit_window(1280, 672)  # 1920×1080 筆電 150%（Windows 11 最低 720p）
    assert (w, h) == (1152, 604) and w <= 1280 and h <= 672


def test_never_larger_than_tiny_work_area():
    assert fit_window(800, 550) == (800, 550)  # 比下限還小的螢幕：不超出可用區域


def test_logical_work_area_on_this_machine_is_plausible():
    area = logical_work_area()
    assert area is None or (600 <= area[0] <= 8000 and 400 <= area[1] <= 5000)
