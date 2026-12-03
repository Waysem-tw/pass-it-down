"""紀錄庫：每筆一個資料夾、錄音副本、人工修正、手動刪除、匯出。

<存放位置>/
  2026-11-24_143012_a1b2/
    audio.webm      原始錄音副本（keep_audio_copy=True 時）
    record.json     這筆紀錄的內容

- 人工修正放 edits，result.fields 保持原始整理結果（修正後原值仍可查）
- 系統不自動刪除任何紀錄或錄音，只有 delete() 手動刪選取的那筆
- 寫 record.json 一律先寫暫存檔再取代
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_ID = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}_[0-9a-f]{4}$")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class RecordStore:
    """紀錄的唯一擁有者；server、watcher、ui 都透過它讀寫。"""

    def __init__(self, base_dir: str | Path) -> None:
        self.base = Path(base_dir)
        self._lock = threading.Lock()

    # ---- 內部 ----

    def _dir(self, record_id: str) -> Path:
        if not isinstance(record_id, str) or not _ID.match(record_id):
            raise KeyError(f"紀錄編號格式不正確：{record_id!r}")
        return self.base / record_id

    def _read(self, record_id: str) -> dict:
        path = self._dir(record_id) / "record.json"
        if not path.is_file():
            raise KeyError(f"找不到紀錄：{record_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _write(self, record: dict) -> None:
        path = self._dir(record["id"]) / "record.json"
        tmp = path.with_name("record.json.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    # ---- 建立與寫入結果 ----

    def create(self, audio_path: str | Path, template: str, keep_copy: bool = True,
               original_name: str | None = None) -> dict:
        """登記一筆（狀態 queued）。keep_copy 時把錄音複製進紀錄資料夾，之後可換模型重轉。

        original_name：上傳的檔案沒有可長期參照的原始路徑，以原始檔名取代 audio.original_path。
        """
        src = Path(audio_path)
        if not src.is_file():
            raise FileNotFoundError(f"找不到錄音檔：{src}")
        with self._lock:
            self.base.mkdir(parents=True, exist_ok=True)
            while True:
                record_id = f"{datetime.now():%Y-%m-%d_%H%M%S}_{secrets.token_hex(2)}"
                folder = self.base / record_id
                if not folder.exists():
                    folder.mkdir()
                    break
            copy = None
            if keep_copy:
                dst = folder / f"audio{src.suffix.lower()}"
                shutil.copy2(src, dst)
                copy = dst.name
            record = {
                "id": record_id,
                "created_at": _now(),
                "audio": {"original_path": original_name or str(src), "copy": copy},
                "result": {"status": "queued", "transcript": None, "fields": {}, "missing": [], "dropped": [],
                           "template": template, "llm_backend": None, "error": None},
                "edits": {},
            }
            self._write(record)
            return record

    def audio_path(self, record_id: str) -> Path:
        """要送去轉錄的檔：有副本用副本，否則用原始路徑。"""
        record = self._read(record_id)
        copy = record["audio"]["copy"]
        return self._dir(record_id) / copy if copy else Path(record["audio"]["original_path"])

    def audio_copy(self, record_id: str) -> Path | None:
        """播放用：只回紀錄資料夾裡的錄音副本；沒有副本回 None。不回原始路徑——不讓 API 讀紀錄以外的檔。"""
        record = self._read(record_id)
        copy = record["audio"]["copy"]
        path = self._dir(record_id) / copy if copy else None
        return path if path is not None and path.is_file() else None

    def set_result(self, record_id: str, result: Any, llm_backend: str | None = None,
                   labels: dict[str, str] | None = None) -> dict:
        """寫入 voice-core 的 CaseResult。labels＝欄位 key → 顯示名稱（存下當時的模板欄名，模板日後改了匯出仍正確）。"""
        with self._lock:
            record = self._read(record_id)
            t = result.transcript
            record["result"] = {
                "status": result.status,
                "transcript": None if t is None else {
                    "text": t.text, "backend": t.backend, "seconds": t.seconds,
                    "segments": [{"start": s.start, "end": s.end, "text": s.text} for s in getattr(t, "segments", ())]},
                # span：原句所在段落的 [開始秒, 結束秒]；沒有就不寫這個鍵
                "fields": {k: {"text": v.text, "quote": v.quote,
                               **({"span": list(v.span)} if getattr(v, "span", None) else {})}
                           for k, v in result.fields.items()},
                "missing": list(result.missing),
                "dropped": list(result.dropped),
                "template": result.template,
                "llm_backend": llm_backend,
                "error": result.error,
            }
            if labels:
                record["labels"] = dict(labels)
            self._write(record)
            return record

    def start_rerun(self, record_id: str) -> dict:
        """重跑前：狀態改回 queued、清掉人工修正、清掉舊錯誤訊息。
        逐字稿與欄位先留著，等新結果由 set_result 整個覆蓋——重跑失敗時逐字稿仍在。"""
        with self._lock:
            record = self._read(record_id)
            record["result"]["status"] = "queued"
            record["result"]["error"] = None
            record["edits"] = {}
            self._write(record)
            return record

    def restore_result(self, record_id: str, old_result: dict, error: str) -> dict:
        """重新轉錄失敗時放回重跑前的結果、附上失敗原因：不讓一次失敗的重轉吃掉原本的逐字稿與欄位。"""
        with self._lock:
            record = self._read(record_id)
            record["result"] = {**old_result, "error": error}
            self._write(record)
            return record

    # ---- 讀取 ----

    def get(self, record_id: str) -> dict:
        with self._lock:
            return self._read(record_id)

    def list(self, limit: int = 50, offset: int = 0) -> list[dict]:
        """最近的在前。資料夾名稱以時間開頭（精確到秒）；同一秒的多筆（例如一次拖好幾個檔）再依資料夾建立時間排。"""
        if not self.base.is_dir():
            return []

        def order(p: Path) -> tuple[str, int]:
            st = p.stat()
            return p.name[:17], getattr(st, "st_birthtime_ns", st.st_ctime_ns)  # 編號前 17 字＝%Y-%m-%d_%H%M%S

        folders = [p for p in self.base.iterdir() if p.is_dir() and _ID.match(p.name)]
        ids = [p.name for p in sorted(folders, key=order, reverse=True)]
        out = []
        for record_id in ids[offset:offset + limit]:
            try:
                out.append(self.get(record_id))
            except (KeyError, json.JSONDecodeError):
                continue  # 寫到一半或損壞的資料夾不擋清單
        return out

    # ---- 人工修正與刪除 ----

    def edit_field(self, record_id: str, key: str, text: str) -> dict:
        """人工修正一欄：寫進 edits，result.fields 原值保留。只能改這筆結果裡有的欄位。"""
        if not isinstance(text, str):
            raise ValueError("修正內容必須是文字")
        with self._lock:
            record = self._read(record_id)
            if key not in record["result"]["fields"]:
                raise ValueError(f"這筆紀錄沒有欄位「{key}」（尚未整理或欄位不存在）")
            record["edits"][key] = {"text": text.strip(), "at": _now()}
            self._write(record)
            return record

    def drop_audio_copy(self, record_id: str) -> dict:
        """刪掉這筆的錄音副本（上傳檔在使用者關閉「保存錄音副本」時，轉錄完才刪）。紀錄本身保留。"""
        with self._lock:
            record = self._read(record_id)
            copy = record["audio"]["copy"]
            if copy:
                (self._dir(record_id) / copy).unlink(missing_ok=True)
                record["audio"]["copy"] = None
                self._write(record)
            return record

    def delete(self, record_id: str) -> None:
        """手動刪除選取的一筆（含錄音副本）。系統不會自動呼叫。"""
        with self._lock:
            folder = self._dir(record_id)
            if not (folder / "record.json").is_file():
                raise KeyError(f"找不到紀錄：{record_id}")
            shutil.rmtree(folder)

    # ---- 匯出（C4：JSON、Markdown、CSV）----

    @staticmethod
    def effective_fields(record: dict) -> dict[str, dict]:
        """畫面與匯出用：每欄的現行文字（有人工修正就用修正值）、原句、是否修正過、原始文字。"""
        out = {}
        for key, value in record["result"]["fields"].items():
            edit = record.get("edits", {}).get(key)
            out[key] = {"text": edit["text"] if edit else value["text"], "quote": value["quote"],
                        "edited": edit is not None, "original": value["text"]}
        return out

    def export_json(self, record_id: str) -> str:
        return json.dumps(self.get(record_id), ensure_ascii=False, indent=2)

    def export_markdown(self, record_id: str) -> str:
        record = self.get(record_id)
        result = record["result"]
        labels = record.get("labels", {})
        lines = [f"# 語音紀錄 {record['id']}", "", f"- 時間：{record['created_at']}",
                 f"- 模板：{result['template']}", f"- 狀態：{_status_text(result)}", ""]
        missing, dropped = set(result["missing"]), set(result["dropped"])
        for key, f in self.effective_fields(record).items():
            label = labels.get(key, key)
            if f["edited"] and (key in dropped or key in missing):  # 人工補上的空欄：沒有原句可附
                was = "被清空" if key in dropped else "未提及"
                lines += [f"## {label}", "", f["text"] + "（人工補上）", "", f"原始整理：{was}", ""]
            elif key in dropped:
                lines += [f"## {label}", "", "（被清空：原句在逐字稿裡找不到）", ""]
            elif key in missing:
                lines += [f"## {label}", "", "（未提及）", ""]
            else:
                lines += [f"## {label}", "", f["text"] + ("（已人工修正）" if f["edited"] else ""), "",
                          f"> 原句：{f['quote']}", ""]
                if f["edited"]:
                    lines += [f"原始整理：{f['original']}", ""]
        transcript = (result.get("transcript") or {}).get("text")
        lines += ["## 逐字稿", "", transcript or "（無）", ""]
        return "\n".join(lines)

    def export_csv(self, record_ids: list[str]) -> bytes:
        """多筆匯出成一張表，UTF-8 BOM 讓 Excel 直接開不亂碼。欄位取所有紀錄的聯集。"""
        records = [self.get(i) for i in record_ids]
        keys: list[str] = []
        labels: dict[str, str] = {}
        for r in records:
            for k in r["result"]["fields"]:
                if k not in keys:
                    keys.append(k)
            labels.update(r.get("labels", {}))
        buf = io.StringIO()
        writer = csv.writer(buf)
        header = ["編號", "時間", "模板", "狀態"]
        for k in keys:
            name = labels.get(k, k)
            header += [name, f"{name}（原句）", f"{name}（已修正）"]
        writer.writerow(header + ["逐字稿"])
        for r in records:
            eff = self.effective_fields(r)
            row = [r["id"], r["created_at"], r["result"]["template"], _status_text(r["result"])]
            for k in keys:
                f = eff.get(k)
                row += [f["text"], f["quote"], "是" if f["edited"] else ""] if f else ["", "", ""]
            writer.writerow(row + [(r["result"].get("transcript") or {}).get("text", "")])
        return "﻿".encode("utf-8") + buf.getvalue().encode("utf-8")


def _status_text(result: dict) -> str:
    return {"queued": "排隊中", "ok": "完成", "extract_skipped": "未整理", "transcribe_failed": "轉錄失敗",
            "extract_failed": "整理失敗"}.get(result["status"], result["status"]) + (
        f"（{result['error']}）" if result.get("error") else "")
