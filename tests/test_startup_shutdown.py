"""記憶體與收尾：第一次設定期間不預熱、按「完成」才預熱；結束時不被背景工作留住。

一律用暫存資料夾＋假金鑰庫＋假後端，不碰本機真的設定與認證管理員。
"""

import dataclasses
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import exit_after_background  # noqa: E402
from app.service import Service  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402


class WarmCountingASR:
    name = "local:small"

    def __init__(self):
        self.warmed = 0

    def warm_up(self):
        self.warmed += 1

    def transcribe(self, path, glossary):
        return "x"


def make_service(tmp_path, saved: bool):
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    if saved:
        store.save(Settings(storage_dir=str(tmp_path / "紀錄")))
    asr = WarmCountingASR()
    service = Service(store, config_hook=lambda c: dataclasses.replace(c, asr=asr, llm=None))
    service.records.base = tmp_path / "紀錄"
    return service, asr


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_first_run_skips_warm_up_until_wizard_saved(tmp_path):
    service, asr = make_service(tmp_path, saved=False)
    try:
        assert service.first_run and service.warm_up_if_ready() is False
        time.sleep(0.1)
        assert asr.warmed == 0  # 第一次設定期間不載入模型
        service.apply_settings(Settings(storage_dir=str(tmp_path / "紀錄")))  # 精靈按「完成」
        assert wait_for(lambda: asr.warmed == 1)
    finally:
        service.close()


def test_normal_start_warms_up_and_later_saves_do_not_rewarm(tmp_path):
    service, asr = make_service(tmp_path, saved=True)
    try:
        assert service.warm_up_if_ready() is True
        assert wait_for(lambda: asr.warmed == 1)
        service.apply_settings(Settings(storage_dir=str(tmp_path / "紀錄")))  # 一般存檔不重複預熱
        time.sleep(0.1)
        assert asr.warmed == 1
    finally:
        service.close()


def test_exit_after_background_forces_exit_only_when_threads_linger():
    calls = []
    assert exit_after_background(timeout=0.2, exit_fn=calls.append) is False and calls == []
    stop = threading.Event()
    t = threading.Thread(target=stop.wait, args=(5,), daemon=False)  # 模擬還在轉錄的工作執行緒
    t.start()
    try:
        t0 = time.perf_counter()
        assert exit_after_background(timeout=0.3, exit_fn=calls.append) is True
        assert calls == [0] and time.perf_counter() - t0 < 1.5  # 最多等 timeout，不等工作做完
    finally:
        stop.set()
        t.join()
