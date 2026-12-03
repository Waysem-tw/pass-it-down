"""監看資料夾：輪詢、已處理清單、結果寫在原檔旁（用輪詢，不另裝 watchdog）。

- 每 interval 秒掃一次 service.settings.watch_dir（設定改了下一輪就跟著換；空值＝暫停）
- 連續兩次掃描大小與修改時間都沒變才送出，避免處理到還在複製中的檔
- 已處理：錄音旁已有同名結果檔（<主檔名>.json），或已處理清單裡記著同樣的大小與修改時間 → 跳過；重新啟動也不重做
- 已處理清單 <存放位置>/_watched.json 由本模組擁有
- 結果檔＝完整紀錄 JSON
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".webm", ".ogg", ".flac", ".aac", ".mp4"}


class Watcher:
    def __init__(self, service, interval: float = 2.0) -> None:
        self.service = service
        self.interval = interval
        self._seen: dict[str, tuple[int, float]] = {}  # 上一輪看到的大小與修改時間（穩定性判斷）
        self._inflight: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    # ---- 已處理清單 ----

    @property
    def _list_path(self) -> Path:
        return self.service.records.base / "_watched.json"

    def _load(self) -> dict:
        try:
            return json.loads(self._list_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _mark(self, path: Path, size: int, mtime: float, record_id: str) -> None:
        with self._lock:
            done = self._load()
            done[str(path)] = {"size": size, "mtime": mtime, "id": record_id}
            self._list_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._list_path.with_name("_watched.json.tmp")
            tmp.write_text(json.dumps(done, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._list_path)

    @staticmethod
    def result_path(audio: Path) -> Path:
        return audio.with_suffix(".json")

    # ---- 掃描 ----

    def scan_once(self) -> list[Path]:
        """掃一輪，回傳這輪送出的檔。測試直接呼叫，不靠計時。"""
        folder = self.service.settings.watch_dir
        if not folder:
            self._seen.clear()
            return []
        folder = Path(folder)
        if not folder.is_dir():
            self.last_error = f"監看資料夾不存在：{folder}"
            return []
        self.last_error = None
        done = self._load()
        current: dict[str, tuple[int, float]] = {}
        submitted = []
        for path in sorted(folder.iterdir()):
            name = path.name
            if not path.is_file() or path.suffix.lower() not in AUDIO_EXTS or name.startswith((".", "~$")):
                continue
            stat = path.stat()
            sig = (stat.st_size, stat.st_mtime)
            key = str(path)
            current[key] = sig
            if key in self._inflight or self.result_path(path).exists():
                continue
            prev = done.get(key)
            if prev and (prev["size"], prev["mtime"]) == sig:
                continue
            if self._seen.get(key) != sig or stat.st_size == 0:  # 第一次看到或還在變動：等下一輪
                continue
            if self._submit(path, sig):
                submitted.append(path)
        self._seen = current
        return submitted

    def _submit(self, path: Path, sig: tuple[int, float]) -> bool:
        key = str(path)
        try:
            record, future = self.service.submit(path)
        except Exception as error:  # 轉錄後端無法啟動等：記下原因，下一輪再試
            self.last_error = f"{path.name}：{error}"
            return False
        self._inflight.add(key)
        self._mark(path, sig[0], sig[1], record["id"])

        def write_result(_f) -> None:  # 排在服務層寫回紀錄之後執行（Future 回呼依加入順序）
            try:
                text = self.service.records.export_json(record["id"])
                out = self.result_path(path)
                tmp = out.with_name(out.name + ".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, out)
            except Exception as error:
                self.last_error = f"{path.name} 結果檔寫入失敗：{type(error).__name__}"
            finally:
                self._inflight.discard(key)

        future.add_done_callback(write_result)
        return True

    # ---- 執行緒 ----

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="watch-folder", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.scan_once()
            except Exception as error:  # 掃描出錯不讓執行緒死掉
                self.last_error = f"掃描失敗：{type(error).__name__}: {error}"

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.interval + 1)
