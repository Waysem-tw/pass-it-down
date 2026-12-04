"""服務層：串起設定、紀錄庫、voice-core（本機 API 與監看資料夾共用）。

「收到錄音 → 建紀錄 → 送 VoiceHelper → 寫回結果」只在這裡寫一份。
VoiceHelper 一個行程一個，由這裡擁有；設定存檔後在這裡呼叫 reconfigure（不需重啟）。

設定有錯（例如選了 Gemini 卻沒有金鑰）時不讓程式起不來：改用「只轉錄、不整理」啟動，錯誤原因放 config_error 給畫面顯示。
"""

from __future__ import annotations

import dataclasses
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Callable

from voice_core import Config, Segment, Transcript, VoiceHelper  # noqa: E402  來源見 app/__init__.py

from .models import ModelManager  # noqa: E402
from .settings import Settings, SettingsStore  # noqa: E402
from .store import RecordStore  # noqa: E402

VERSION = "0.1.1"


class RerunRefused(Exception):
    """這筆現在不能重跑（正在處理、沒有逐字稿、沒有錄音副本）；訊息直接給使用者看。"""


def _transcript_from(saved: dict | None) -> Transcript | None:
    """把紀錄裡存的逐字稿還原成 voice-core 的 Transcript（含分段，重新整理後欄位照樣有播放區間）。空白回 None。"""
    if not saved or not str(saved.get("text") or "").strip():
        return None
    segments = tuple(Segment(float(s["start"]), float(s["end"]), str(s["text"])) for s in saved.get("segments") or ())
    return Transcript(text=saved["text"], backend=str(saved.get("backend") or ""),
                      seconds=float(saved.get("seconds") or 0.0), segments=segments)


class Service:
    def __init__(self, settings_store: SettingsStore,
                 config_hook: Callable[[Config], Config] | None = None,
                 models: ModelManager | None = None) -> None:
        """config_hook：建立與重新設定前都會先經過它（測試用來換成假後端；正式執行不給）。"""
        self.models = models or ModelManager()
        self.on_applied: list[Callable[[Settings], None]] = []  # 設定套用後通知（例如同步開機自動啟動）
        self.settings_store = settings_store
        self.first_run = settings_store.is_first_run()
        self.settings: Settings = settings_store.load()
        settings_store.adopt_unowned_keys(self.settings)
        self.records = RecordStore(self.settings.storage_dir)
        self._hook = config_hook or (lambda c: c)
        self._lock = threading.Lock()
        self.helper: VoiceHelper | None = None
        self.config_error: str | None = None
        self._busy: set[str] = set()  # 本次執行送出、尚未寫回的紀錄編號
        self._build_helper()

    # ---- VoiceHelper ----

    def _build_helper(self) -> None:
        try:
            config = self.settings_store.to_config(self.settings)
        except ValueError as error:  # 模板不見了等
            self.config_error = str(error)
            return
        try:
            self._install(config)
            self.config_error = None
        except ValueError as error:
            self.config_error = str(error)
            try:  # 整理後端設定有錯 → 先只轉錄
                self._install(dataclasses.replace(config, llm=None))
            except ValueError as error2:  # 連轉錄後端都錯
                self.config_error = f"{error}；{error2}"

    def _install(self, config: Config) -> None:
        config = self._hook(config)
        if self.helper is None:
            self.helper = VoiceHelper(config)
        else:
            self.helper.reconfigure(config)

    def apply_settings(self, new: Settings) -> str | None:
        """驗證並存檔，接著套用（不需重啟）。回傳 config_error（None＝全部正常）。存檔失敗丟 ValueError、不改現行設定。"""
        with self._lock:
            self.settings_store.save(new)
            self.settings = new
            was_first_run, self.first_run = self.first_run, False
            if Path(new.storage_dir) != self.records.base:
                self.records = RecordStore(new.storage_dir)
            self._build_helper()
            error = self.config_error
        if was_first_run:
            self.warm_up_if_ready()  # 第一次設定按「完成」才預熱（啟動時刻意略過，見 warm_up_if_ready）
        for listener in self.on_applied:
            try:
                listener(new)
            except Exception as exc:  # 通知失敗（例如寫登錄被擋）不影響設定本身
                error = f"{error}；{exc}" if error else f"設定已存，但 {exc}"
        return error

    def warm_up_if_ready(self) -> bool:
        """背景預熱轉錄模型；第一次設定還沒完成時不預熱，回傳是否有排入。

        第一次設定期間就預熱的話，會載入約 0.5 GB 並吃滿 CPU，
        和 WebView2 啟動搶資源；使用者也可能在精靈裡改選別的模型，先載 small 是白工。
        """
        if self.first_run or self.helper is None:
            return False
        self.helper.warm_up()
        return True

    def clear_key(self, slot: str) -> str | None:
        """從認證管理員刪金鑰並重建 VoiceHelper（執行中不再持有該金鑰）。回傳 config_error。slot 不對丟 ValueError。"""
        with self._lock:
            self.settings_store.delete_key(slot)
            self._build_helper()
            return self.config_error

    # ---- 送件 ----

    def submit(self, audio_path: str | Path, original_name: str | None = None,
               is_upload: bool = False, extract: bool | None = None) -> tuple[dict, Future]:
        """建紀錄並送去處理，回 (紀錄, Future[CaseResult])。完成時自動寫回紀錄庫。

        is_upload：上傳檔沒有原檔可參照，一律先複製進紀錄資料夾；使用者關閉保存副本時，處理完再刪副本。
        extract：None＝照設定「錄音進來就自動整理」（畫面、監看資料夾都走這裡）；本機 API 可明確指定。
        """
        helper = self._require_helper()
        settings, records = self.settings, self.records
        keep = settings.keep_audio_copy
        record = records.create(audio_path, settings.template, keep_copy=keep or is_upload, original_name=original_name)
        do_extract = settings.auto_extract if extract is None else extract
        future = self._watch(record["id"], records, helper.submit(records.audio_path(record["id"]), extract=do_extract),
                             drop_copy=is_upload and not keep)
        return record, future

    # ---- 重跑 ----

    def is_busy(self, record_id: str) -> bool:
        """這筆正在排隊或處理中（本次執行送出的）。紀錄檔寫著 queued 但不在這裡的，是上次程式中斷留下的，可以重跑。"""
        with self._lock:
            return record_id in self._busy

    def rerun(self, record_id: str, mode: str) -> dict:
        """mode＝"extract"：沿用逐字稿重新整理；"transcribe"：從錄音副本用目前模型重轉，轉完照開關決定要不要整理。

        不能重跑丟 RerunRefused（正在處理、沒有逐字稿、沒有錄音副本）；找不到紀錄丟 KeyError。回寫入 queued 後的紀錄。
        """
        if mode not in ("extract", "transcribe"):
            raise ValueError("mode 必須是 extract 或 transcribe")
        helper = self._require_helper()
        records = self.records
        record = records.get(record_id)
        with self._lock:  # 檢查與登記同一把鎖：連按兩次只會送出一次
            if record_id in self._busy:
                raise RerunRefused("這筆正在處理中，等它跑完再重跑")
            self._busy.add(record_id)
        try:
            old_result = record["result"]
            if mode == "extract":
                transcript = _transcript_from(old_result.get("transcript"))
                if transcript is None:
                    raise RerunRefused("這筆沒有逐字稿可以重新整理，請改用「重新轉錄」")
                source, do_extract = transcript, True
            else:
                source = records.audio_copy(record_id)
                if source is None:
                    raise RerunRefused("這筆沒有保存錄音副本，無法重新轉錄")
                do_extract = self.settings.auto_extract
            future = helper.submit(source, extract=do_extract)
            updated = records.start_rerun(record_id)
        except BaseException:
            with self._lock:
                self._busy.discard(record_id)
            raise
        self._watch(record_id, records, future, restore=old_result if mode == "transcribe" else None)
        return updated

    def _require_helper(self) -> VoiceHelper:
        if self.helper is None:
            raise RuntimeError(f"轉錄後端無法啟動：{self.config_error}")
        return self.helper

    def _watch(self, record_id: str, records: RecordStore, future: Future, drop_copy: bool = False,
               restore: dict | None = None) -> Future:
        """登記處理中、完成時寫回紀錄庫（新送件與重跑共用這一條路）。

        restore：重新轉錄失敗時要放回的舊結果（不讓失敗的重轉吃掉原本的逐字稿）。
        """
        template = self.settings_store.get_template(self.settings.template)
        labels = {f.key: f.label for f in template.fields} if template else None
        llm_name = self.helper.status()["llm"] if self.helper else None
        with self._lock:
            self._busy.add(record_id)

        def done(f: Future) -> None:
            try:
                result = f.result()
                if restore is not None and result.status == "transcribe_failed":
                    records.restore_result(record_id, restore, f"重新轉錄失敗，已保留原結果：{result.error}")
                else:  # 沒有整理（只轉錄、未設整理後端）就不記整理後端，免得畫面寫著「整理：某模型」卻沒整理
                    records.set_result(record_id, result, labels=labels,
                                       llm_backend=None if result.status == "extract_skipped" else llm_name)
                if drop_copy:
                    records.drop_audio_copy(record_id)
            except Exception:  # 紀錄寫不回去（例如使用者在處理中手動刪了這筆）不讓工作執行緒出錯
                pass
            finally:
                with self._lock:
                    self._busy.discard(record_id)

        future.add_done_callback(done)
        return future

    def download_model(self, name: str) -> str:
        """背景下載本機轉錄模型；下載完若正是目前選用的模型，接著預熱。"""
        def done(model: str) -> None:
            asr = self.settings.asr
            if asr.get("type") == "local" and asr.get("model", "small") == model and self.helper:
                self.helper.warm_up()
        return self.models.download(name, on_done=done)

    def status(self) -> dict:
        helper_status = self.helper.status() if self.helper else {"asr": None, "asr_state": "無法啟動", "llm": None,
                                                                  "template": self.settings.template, "queue": 0,
                                                                  "closed": False}
        return {**helper_status, "version": VERSION, "first_run": self.first_run, "config_error": self.config_error,
                "storage_dir": self.settings.storage_dir, "watch_dir": self.settings.watch_dir}

    def close(self) -> None:
        if self.helper is not None:
            self.helper.close()
