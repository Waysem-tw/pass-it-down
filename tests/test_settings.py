"""設定重開後保留；設定檔內看不到金鑰。用假金鑰庫，不碰真的 Windows 認證管理員。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.settings import Settings, SettingsStore  # noqa: E402
from voice_core import MAINTENANCE_4, Field, Template  # noqa: E402

SECRET = "AIza-SECRET-in-test-999"


class FakeSecrets:
    def __init__(self):
        self.data = {}

    def get(self, slot):
        return self.data.get(slot)

    def set(self, slot, value):
        self.data[slot] = value

    def delete(self, slot):
        self.data.pop(slot, None)


@pytest.fixture
def store(tmp_path):
    return SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())


def test_empty_fake_secrets_is_kept_not_replaced_by_keyring(tmp_path):
    """回歸：空的 dict 型假金鑰庫被 `or` 當成假，退回真的認證管理員，畫面測試改寫並刪掉本機真金鑰。"""
    class DictSecrets(dict):
        def set(self, k, v):
            self[k] = v

        def delete(self, k):
            self.pop(k, None)

    fake = DictSecrets()
    s = SettingsStore(app_dir=tmp_path / "設定", secrets=fake)
    assert s.secrets is fake
    s.set_key("llm", "X", "gemini")
    assert list(fake) == ["llm"] and s.stored_key("llm").value == "X"


def test_first_run_until_saved(store):
    assert store.is_first_run()
    assert store.load() == Settings()  # 沒有設定檔回預設
    store.save(Settings())
    assert not store.is_first_run()


def test_settings_persist_across_reopen(store, tmp_path):
    s = Settings(watch_dir=str(tmp_path / "監看"), port=8765, autostart=True, keep_audio_copy=False,
                 llm={"type": "openai", "base_url": "http://localhost:11434/v1", "model": "qwen2.5"})
    store.save(s)
    reopened = SettingsStore(app_dir=store.app_dir, secrets=store.secrets)  # 模擬程式重開
    assert reopened.load() == s


def test_defaults_match_spec():
    s = Settings()
    assert s.llm is None and s.autostart is False and s.keep_audio_copy is True  # 預設值
    assert s.template == MAINTENANCE_4.name and s.port == 8700


def test_key_never_written_to_file(store):
    s = Settings(llm={"type": "gemini", "model": "gemini-2.5-pro", "api_key": SECRET})
    store.save(s)
    text = store.path.read_text(encoding="utf-8")
    assert SECRET not in text and "api_key" not in text
    assert store.stored_key("llm") == (SECRET, "gemini")  # 移進認證管理員，並記下屬於哪個服務
    assert "api_key" not in s.llm  # 呼叫端手上的物件也拿掉
    view = store.public_view(store.load())
    assert view["llm_key_set"] is True and SECRET not in json.dumps(view, ensure_ascii=False)


def test_to_config_injects_key_and_repr_masks(store):
    store.save(Settings(llm={"type": "gemini", "model": "gemini-2.5-pro"}))
    store.set_key("llm", SECRET, "gemini")
    config = store.to_config(store.load())
    assert config.llm["api_key"] == SECRET
    assert SECRET not in repr(config)
    assert config.template == MAINTENANCE_4


def test_key_management(store):
    assert not store.has_key("llm")
    store.set_key("llm", "  k  ", "gemini")
    assert store.stored_key("llm").value == "k" and store.has_key("llm")
    store.delete_key("llm")
    assert not store.has_key("llm")
    with pytest.raises(ValueError):
        store.set_key("llm", "  ", "gemini")
    with pytest.raises(ValueError):
        store.set_key("other", "k", "gemini")


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"port": 80}, "port"),
        ({"port": True}, "port"),
        ({"llm": {"type": "claude"}}, "llm"),
        ({"asr": {"type": "azure"}}, "asr"),
        ({"autostart": "yes"}, "autostart"),
        ({"storage_dir": " "}, "storage_dir"),
        ({"template": "不存在的模板"}, "找不到模板"),
    ],
)
def test_save_rejects_invalid(store, kwargs, match):
    with pytest.raises(ValueError, match=match):
        store.save(Settings(**kwargs))
    assert store.is_first_run()  # 驗證失敗不寫檔


def test_load_errors(store):
    store.app_dir.mkdir(parents=True)
    store.path.write_text("{壞掉", encoding="utf-8")
    with pytest.raises(ValueError, match="格式錯誤"):
        store.load()
    store.path.write_text(json.dumps({"color": "red"}), encoding="utf-8")
    with pytest.raises(ValueError, match="不認得的欄位"):
        store.load()


def test_atomic_write_leaves_no_tmp(store):
    store.save(Settings())
    assert not list(store.app_dir.glob("*.tmp"))


# ---- 模板 ----

CUSTOM = Template("設備巡檢", "設備巡檢紀錄", (Field("equipment", "設備", "提到的設備"),), glossary=("空壓機",))


def test_templates_crud(store):
    assert [t.name for t in store.list_templates()] == [MAINTENANCE_4.name]
    store.save_template(CUSTOM)
    assert store.get_template("設備巡檢") == CUSTOM
    store.save(Settings(template="設備巡檢"))
    assert SettingsStore(app_dir=store.app_dir, secrets=store.secrets).load().template == "設備巡檢"
    with pytest.raises(ValueError, match="使用中"):
        store.delete_template("設備巡檢", in_use="設備巡檢")
    store.delete_template("設備巡檢", in_use=MAINTENANCE_4.name)
    assert store.get_template("設備巡檢") is None


def test_builtin_template_protected(store):
    with pytest.raises(ValueError, match="內建"):
        store.save_template(Template(MAINTENANCE_4.name, "改", MAINTENANCE_4.fields))
    with pytest.raises(ValueError, match="內建"):
        store.delete_template(MAINTENANCE_4.name)
    store.save_template(Template("x", "情境", MAINTENANCE_4.fields, builtin=True))
    assert store.get_template("x").builtin is False  # 自訂模板一律存成非內建
