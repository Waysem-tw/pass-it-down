"""丟檔產生結果；重啟不重複處理。直接呼叫 scan_once，不靠計時。"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.service import Service  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from app.watcher import Watcher  # noqa: E402
from tests.test_server import hook  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402


@pytest.fixture
def env(tmp_path):
    watch = tmp_path / "監看"
    watch.mkdir()
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄"), watch_dir=str(watch), keep_audio_copy=False,
                        llm={"type": "openai", "base_url": "http://localhost:11434/v1", "model": "m"}))
    service = Service(store, config_hook=hook)
    yield service, watch
    service.close()


def wait_result(path: Path, timeout=5.0) -> dict:
    out = path.with_suffix(".json")
    end = time.time() + timeout
    while time.time() < end:
        if out.exists():
            return json.loads(out.read_text(encoding="utf-8"))
        time.sleep(0.05)
    raise AssertionError(f"沒有產生結果檔：{out}")


def drop(watch: Path, name="錄音.webm", content=b"audio") -> Path:
    p = watch / name
    p.write_bytes(content)
    return p


def test_drop_file_produces_result(env):
    service, watch = env
    w = Watcher(service)
    audio = drop(watch)
    assert w.scan_once() == []  # 第一次看到先等一輪（可能還在複製）
    assert w.scan_once() == [audio]
    rec = wait_result(audio)
    assert rec["result"]["status"] == "ok" and rec["result"]["fields"]["observed"]["text"] == "刀尖崩刃"
    assert rec["audio"] == {"original_path": str(audio), "copy": None}  # 監看檔照設定不複製
    assert w.scan_once() == []


def test_restart_does_not_reprocess(env):
    service, watch = env
    audio = drop(watch)
    w = Watcher(service)
    w.scan_once(), w.scan_once()
    wait_result(audio)
    n = len(service.records.list())
    fresh = Watcher(service)  # 模擬重新啟動
    assert fresh.scan_once() == [] and fresh.scan_once() == []
    assert len(service.records.list()) == n


def test_processed_list_prevents_rerun_even_if_result_deleted(env):
    service, watch = env
    audio = drop(watch)
    w = Watcher(service)
    w.scan_once(), w.scan_once()
    wait_result(audio).get("id")
    audio.with_suffix(".json").unlink()  # 使用者刪掉結果檔
    fresh = Watcher(service)
    assert fresh.scan_once() == [] and fresh.scan_once() == []  # 已處理清單記得，不重做


def test_existing_result_file_skipped(env):
    service, watch = env
    audio = drop(watch)
    audio.with_suffix(".json").write_text("{}", encoding="utf-8")
    w = Watcher(service)
    assert w.scan_once() == [] and w.scan_once() == []
    assert service.records.list() == []


def test_waits_while_file_still_changing(env):
    service, watch = env
    w = Watcher(service)
    audio = drop(watch, content=b"part")
    w.scan_once()
    audio.write_bytes(b"part-more")  # 還在複製
    assert w.scan_once() == []
    assert w.scan_once() == [audio]


def test_modified_file_reprocessed(env):
    service, watch = env
    audio = drop(watch)
    w = Watcher(service)
    w.scan_once(), w.scan_once()
    wait_result(audio)
    audio.with_suffix(".json").unlink()
    audio.write_bytes(b"new recording")  # 同名換成新錄音
    os.utime(audio, (time.time() + 5, time.time() + 5))
    w.scan_once()
    assert w.scan_once() == [audio]


def test_ignores_non_audio_and_temp(env):
    service, watch = env
    for name in ("說明.txt", "結果.json", ".hidden.wav", "~$暫存.wav"):
        drop(watch, name)
    w = Watcher(service)
    assert w.scan_once() == [] and w.scan_once() == []


def test_no_watch_dir_is_idle(env, tmp_path):
    service, _watch = env
    service.settings.watch_dir = None
    assert Watcher(service).scan_once() == []
    service.settings.watch_dir = str(tmp_path / "不存在")
    w = Watcher(service)
    assert w.scan_once() == [] and "不存在" in w.last_error


def test_thread_start_stop(env):
    service, watch = env
    w = Watcher(service, interval=0.05)
    w.start()
    audio = drop(watch)
    try:
        wait_result(audio, timeout=5)
    finally:
        w.stop()
    assert not w._thread.is_alive()
