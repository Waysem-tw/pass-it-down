"""設定：讀寫設定檔、首次啟動判斷、金鑰存取、自訂模板。

- 設定檔：<設定資料夾>/settings.json（預設 %APPDATA%\\Waysem\\PassItDown）；**永遠不含金鑰**
- 內部識別碼用 PassItDown；舊版（VoiceHelper）的資料夾與金鑰由 app/legacy.py 搬遷
- 金鑰：Windows 認證管理員（keyring），設定檔只記「已設定」；存檔時若夾帶 api_key 會自動移進認證管理員
- 首次啟動：設定檔不存在＝首次（刪掉設定檔即可模擬）
- 自訂模板：<設定資料夾>/templates.json；內建模板（MAINTENANCE_4）不可改、不可刪
- 寫檔一律先寫暫存檔再取代，寫到一半當掉不會留下壞檔
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Protocol

from voice_core import MAINTENANCE_4, Config, Template  # noqa: E402  來源見 app/__init__.py

KEYRING_SERVICE = "Waysem.PassItDown"
SLOTS = ("llm", "asr")  # 金鑰的存放位置：整理後端、轉錄後端（OpenAI 相容服務才需要）
APP_DIR_NAME = "PassItDown"


def default_app_dir() -> Path:
    return Path(os.environ.get("APPDATA", Path.home())) / "Waysem" / APP_DIR_NAME


def default_storage_dir() -> str:
    return str(Path.home() / "Documents" / "傳下去")


class Secrets(Protocol):
    def get(self, slot: str) -> str | None: ...
    def set(self, slot: str, value: str) -> None: ...
    def delete(self, slot: str) -> None: ...


class KeyringSecrets:
    """Windows 認證管理員。帳號名＝slot；service 預設為本產品，搬遷舊版金鑰時傳舊名。"""

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        self.service = service

    def get(self, slot: str) -> str | None:
        import keyring
        return keyring.get_password(self.service, slot)

    def set(self, slot: str, value: str) -> None:
        import keyring
        keyring.set_password(self.service, slot, value)

    def delete(self, slot: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError
        try:
            keyring.delete_password(self.service, slot)
        except PasswordDeleteError:
            pass


@dataclass
class Settings:
    asr: dict = field(default_factory=lambda: {"type": "local", "model": "small"})
    llm: dict | None = None  # 不設預設整理後端；首次啟動精靈讓使用者選
    template: str = MAINTENANCE_4.name
    storage_dir: str = field(default_factory=default_storage_dir)
    watch_dir: str | None = None
    port: int = 8700
    autostart: bool = False  # 預設不開機自動啟動
    keep_audio_copy: bool = True  # 預設複製保存原始錄音
    auto_extract: bool = True  # 錄音進來就自動整理；關掉＝只轉錄，勾選後再整理

    def validate(self) -> None:
        if not isinstance(self.asr, dict) or self.asr.get("type") not in ("local", "openai"):
            raise ValueError("asr：type 必須是 local 或 openai")
        if self.llm is not None and (not isinstance(self.llm, dict) or self.llm.get("type") not in ("gemini", "openai")):
            raise ValueError("llm：必須是空值，或 type 為 gemini／openai 的設定")
        if not isinstance(self.template, str) or not self.template.strip():
            raise ValueError("template：必須是模板名稱")
        if not isinstance(self.storage_dir, str) or not self.storage_dir.strip():
            raise ValueError("storage_dir：必須是資料夾路徑")
        if self.watch_dir is not None and (not isinstance(self.watch_dir, str) or not self.watch_dir.strip()):
            raise ValueError("watch_dir：必須是空值或資料夾路徑")
        if not isinstance(self.port, int) or isinstance(self.port, bool) or not 1024 <= self.port <= 65535:
            raise ValueError("port：必須是 1024～65535 的整數")
        for name in ("autostart", "keep_audio_copy", "auto_extract"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name}：必須是 true／false")

    @classmethod
    def from_dict(cls, d: dict) -> Settings:
        if not isinstance(d, dict):
            raise ValueError("設定：必須是 JSON 物件")
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(d) - known - {"llm_key_set", "asr_key_set", "config_error"})  # 畫面回傳的唯讀欄位
        if unknown:
            raise ValueError(f"設定：不認得的欄位 {unknown[0]}")
        s = cls(**{k: v for k, v in d.items() if k in known})
        s.validate()
        return s


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class SettingsStore:
    """設定的唯一擁有者。"""

    def __init__(self, app_dir: str | Path | None = None, secrets: Secrets | None = None) -> None:
        self.app_dir = Path(app_dir) if app_dir else default_app_dir()
        # 用 is None，不用 or：傳進來的假金鑰庫若是空的 dict 會被當成「假」，退回真的認證管理員
        # ——測試會因此改寫並刪掉本機真的金鑰
        self.secrets = secrets if secrets is not None else KeyringSecrets()
        self.path = self.app_dir / "settings.json"
        self.templates_path = self.app_dir / "templates.json"

    # ---- 設定 ----

    def is_first_run(self) -> bool:
        return not self.path.is_file()

    def load(self) -> Settings:
        """設定檔不存在回預設值；格式錯丟 ValueError（呼叫端顯示並讓使用者重設）。"""
        if not self.path.is_file():
            return Settings()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(f"設定檔格式錯誤（第 {error.lineno} 行）：{self.path}") from None
        return Settings.from_dict(data)

    def save(self, settings: Settings) -> None:
        """驗證後存檔。asr／llm 裡夾帶的 api_key 會移進認證管理員、不寫進檔案。"""
        settings.validate()
        if self.get_template(settings.template) is None:
            raise ValueError(f"template：找不到模板「{settings.template}」")
        data = asdict(settings)
        for slot in SLOTS:
            spec = data.get(slot)
            if isinstance(spec, dict) and "api_key" in spec:
                key = spec.pop("api_key")
                if key:
                    self.secrets.set(slot, str(key))
                setattr(settings, slot, dict(spec))
        _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    def public_view(self, settings: Settings) -> dict:
        """給畫面與 API 的設定：不含金鑰，只標示是否已設定。"""
        data = asdict(settings)
        data["llm_key_set"] = self.has_key("llm")
        data["asr_key_set"] = self.has_key("asr")
        return data

    # ---- 金鑰 ----

    def set_key(self, slot: str, value: str) -> None:
        self._check_slot(slot)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("金鑰不可為空")
        self.secrets.set(slot, value.strip())

    def delete_key(self, slot: str) -> None:
        self._check_slot(slot)
        self.secrets.delete(slot)

    def has_key(self, slot: str) -> bool:
        self._check_slot(slot)
        return bool(self.secrets.get(slot))

    @staticmethod
    def _check_slot(slot: str) -> None:
        if slot not in SLOTS:
            raise ValueError(f"金鑰位置必須是 {'／'.join(SLOTS)}")

    # ---- 模板 ----

    def _custom_templates(self) -> list[Template]:
        if not self.templates_path.is_file():
            return []
        raw = json.loads(self.templates_path.read_text(encoding="utf-8"))
        return [Template.from_dict(d) for d in raw]

    def list_templates(self) -> list[Template]:
        return [MAINTENANCE_4] + self._custom_templates()

    def get_template(self, name: str) -> Template | None:
        return next((t for t in self.list_templates() if t.name == name), None)

    def save_template(self, template: Template) -> None:
        """新增或覆寫自訂模板。內建模板名稱不可用、builtin 一律存成 false。"""
        if template.name == MAINTENANCE_4.name:
            raise ValueError(f"「{MAINTENANCE_4.name}」是內建模板，不可修改；請換個名稱另存")
        stored = Template(template.name, template.context, template.fields, template.glossary, builtin=False)
        others = [t for t in self._custom_templates() if t.name != stored.name]
        _atomic_write(self.templates_path,
                      json.dumps([t.to_dict() for t in others + [stored]], ensure_ascii=False, indent=2))

    def delete_template(self, name: str, in_use: str | None = None) -> None:
        if name == MAINTENANCE_4.name:
            raise ValueError("內建模板不可刪除")
        if name == in_use:
            raise ValueError("這個模板正在使用中，請先改選其他模板")
        custom = self._custom_templates()
        if not any(t.name == name for t in custom):
            raise ValueError(f"找不到模板「{name}」")
        _atomic_write(self.templates_path,
                      json.dumps([t.to_dict() for t in custom if t.name != name], ensure_ascii=False, indent=2))

    # ---- 自訂標頭 logo----

    LOGO_MAX_BYTES = 1024 * 1024

    def custom_logo(self) -> Path | None:
        for name in ("logo.png", "logo.svg"):
            path = self.app_dir / name
            if path.is_file():
                return path
        return None

    def set_logo(self, data: bytes) -> Path:
        """存自訂 logo。依檔頭內容判斷 PNG／SVG（不信副檔名），上限 1 MB。"""
        if not data:
            raise ValueError("沒有收到檔案內容")
        if len(data) > self.LOGO_MAX_BYTES:
            raise ValueError("檔案超過 1 MB，請縮小後再上傳")
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = "png"
        else:
            head = data[:2048].decode("utf-8", errors="ignore").lstrip("﻿ \t\r\n").lower()
            if head.startswith("<svg") or (head.startswith("<?xml") and "<svg" in head):
                ext = "svg"
            else:
                raise ValueError("只接受 PNG 或 SVG 圖檔")
        self.app_dir.mkdir(parents=True, exist_ok=True)
        target = self.app_dir / f"logo.{ext}"
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        other = self.app_dir / ("logo.svg" if ext == "png" else "logo.png")
        other.unlink(missing_ok=True)
        return target

    def clear_logo(self) -> None:
        for name in ("logo.png", "logo.svg"):
            (self.app_dir / name).unlink(missing_ok=True)

    # ---- 轉成 voice-core 設定 ----

    def to_config(self, settings: Settings) -> Config:
        """組出 voice-core 的 Config：金鑰在這裡才從認證管理員取出、以 api_key 帶入（Config 的 repr 會遮掉）。"""
        template = self.get_template(settings.template)
        if template is None:
            raise ValueError(f"找不到模板「{settings.template}」")

        def with_key(spec: dict | None, slot: str) -> dict | None:
            if spec is None:
                return None
            spec = {k: v for k, v in spec.items() if k != "api_key"}
            key = self.secrets.get(slot)
            if key:
                spec["api_key"] = key
            return spec

        asr = with_key(settings.asr, "asr")
        if asr.get("type") == "local":  # 離線版附帶的模型優先，否則照名稱走 Hugging Face 快取
            from .models import resolve_model
            asr["model"] = resolve_model(asr.get("model", "small"))
        return Config(asr=asr, llm=with_key(settings.llm, "llm"), template=template)
