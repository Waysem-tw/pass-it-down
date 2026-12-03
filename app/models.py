"""本機轉錄模型：查是否已下載、背景下載（首次設定精靈與設定頁使用）。

LocalWhisper 一律離線載入（voice-core），所以模型必須先下載到本機快取；這裡負責「先下載」這一步。
下載走 faster-whisper 的 download_model（Hugging Face），只在使用者按下載時才連網。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Callable

# 離線版安裝檔把模型放在安裝目錄的 models/<名稱>；打包版才有，開發時為 None
BUNDLED_ROOT: Path | None = Path(sys.executable).parent / "models" if getattr(sys, "frozen", False) else None


def bundled_dir(name: str) -> Path | None:
    """安裝目錄附帶的模型資料夾（有 model.bin 才算）；沒有回 None。"""
    if BUNDLED_ROOT is None:
        return None
    folder = BUNDLED_ROOT / name
    return folder if (folder / "model.bin").is_file() else None


def resolve_model(name: str) -> str:
    """給 LocalWhisper 的 model：有附帶的就用資料夾路徑，否則用名稱（走 Hugging Face 快取）。"""
    folder = bundled_dir(name)
    return str(folder) if folder else name

# 說明文字＝實測值（1 段 25 秒真人錄音、筆電 CPU int8）
#   CER small 22.2%／medium 11.1%／turbo 17.8%；轉錄 10.8／24.4／22.0 秒；常駐 +0.32／+0.83／+0.89 GB
# 只有 1 段錄音，多錄幾段後要回來更新；不要寫沒有實測依據的「最準」之類
KNOWN = [
    {"name": "small", "size": "約 0.5 GB", "note": "預設、最快；25 秒錄音約 11 秒"},
    {"name": "medium", "size": "約 1.5 GB", "note": "錯字約為 small 一半；25 秒錄音約 24 秒"},
    {"name": "large-v3-turbo", "size": "約 1.6 GB", "note": "準度介於兩者之間；25 秒錄音約 22 秒"},
]


def _check(name: str) -> bool:
    from faster_whisper.utils import download_model
    try:
        download_model(name, local_files_only=True)
        return True
    except Exception:
        return False


def _download(name: str) -> None:
    from faster_whisper.utils import download_model
    download_model(name)


class ModelManager:
    def __init__(self, checker: Callable[[str], bool] | None = None,
                 downloader: Callable[[str], None] | None = None) -> None:
        self._check = checker or _check
        self._download = downloader or _download
        self._jobs: dict[str, str] = {}  # name → "downloading" | "error: …"
        self._lock = threading.Lock()

    def state(self, name: str) -> str:
        with self._lock:
            job = self._jobs.get(name)
        if job == "downloading":
            return "downloading"
        if bundled_dir(name) or self._check(name):
            return "ready"
        return job or "missing"

    def list(self) -> list[dict]:
        return [{**m, "state": self.state(m["name"])} for m in KNOWN]

    def download(self, name: str, on_done: Callable[[str], None] | None = None) -> str:
        """背景下載。回傳目前狀態；已在下載或已就緒就不重複。"""
        if name not in {m["name"] for m in KNOWN}:
            raise ValueError(f"不認得的模型：{name}（可用：{'、'.join(m['name'] for m in KNOWN)}）")
        current = self.state(name)
        if current in ("downloading", "ready"):
            return current
        with self._lock:
            self._jobs[name] = "downloading"

        def run() -> None:
            try:
                self._download(name)
                result = None
            except Exception as error:
                result = f"error: {type(error).__name__}: {str(error)[:160]}"
            with self._lock:
                if result:
                    self._jobs[name] = result
                else:
                    self._jobs.pop(name, None)
            if result is None and on_done:
                try:
                    on_done(name)
                except Exception:
                    pass

        threading.Thread(target=run, name=f"download-{name}", daemon=True).start()
        return "downloading"
