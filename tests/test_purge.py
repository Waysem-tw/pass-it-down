"""解除安裝時清除設定與金鑰。一律用暫存資料夾＋假認證管理員，不碰本機真的設定與金鑰。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.settings as settings_mod  # noqa: E402
from app import main as main_mod  # noqa: E402
from app.purge import purge_user_data  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402

ISS = Path(__file__).resolve().parents[1] / "scripts" / "installer.iss"


def make_store(tmp_path, storage=None):
    secrets = FakeSecrets()
    store = SettingsStore(app_dir=tmp_path / "Waysem" / "PassItDown", secrets=secrets)
    store.save(Settings(storage_dir=str(storage or tmp_path / "文件" / "傳下去"),
                        llm={"type": "gemini", "model": "gemini-2.5-pro", "api_key": "SECRET"}))
    store.secrets.set("asr", "ASR-SECRET")
    store.app_dir.joinpath("app.log").write_text("log", encoding="utf-8")
    store.app_dir.joinpath("logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    store.app_dir.joinpath("settings.json.tmp").write_text("x", encoding="utf-8")
    return store


def test_purge_removes_keys_files_and_empty_folders(tmp_path):
    store = make_store(tmp_path)
    records = tmp_path / "文件" / "傳下去"
    records.mkdir(parents=True)
    (records / "紀錄.json").write_text("{}", encoding="utf-8")
    assert purge_user_data(store) == []
    assert store.secrets.data == {}  # 整理、轉錄兩把都刪
    assert not (tmp_path / "Waysem").exists()  # 設定資料夾與空的 Waysem 一起移除
    assert (records / "紀錄.json").is_file()  # 錄音紀錄不刪


def test_purge_keeps_records_inside_app_dir(tmp_path):
    """使用者把紀錄存放位置設在設定資料夾裡：只刪自己的檔案，紀錄與資料夾都留著。"""
    inner = tmp_path / "Waysem" / "PassItDown" / "紀錄"
    store = make_store(tmp_path, storage=inner)
    inner.mkdir()
    (inner / "a.json").write_text("{}", encoding="utf-8")
    left = purge_user_data(store)
    assert (inner / "a.json").is_file()
    assert sorted(p.name for p in store.app_dir.iterdir()) == ["紀錄"]
    assert len(left) == 1 and left[0].endswith("保留資料夾")
    assert store.secrets.data == {}


def test_purge_keeps_other_waysem_products(tmp_path):
    store = make_store(tmp_path)
    (tmp_path / "Waysem" / "OtherProduct").mkdir()
    left = purge_user_data(store)
    assert not store.app_dir.exists() and (tmp_path / "Waysem" / "OtherProduct").is_dir()
    assert len(left) == 1 and left[0].endswith("保留資料夾")


def test_purge_idempotent_when_nothing_there(tmp_path):
    store = SettingsStore(app_dir=tmp_path / "Waysem" / "PassItDown", secrets=FakeSecrets())
    assert purge_user_data(store) == []


def test_main_purge_flag_does_not_create_log_or_start(tmp_path, monkeypatch):
    fake = FakeSecrets()
    monkeypatch.setattr(settings_mod, "KeyringSecrets", lambda *a, **k: fake)  # 不碰真的認證管理員（搬遷舊名稱金鑰時也會建一個）
    monkeypatch.setattr(main_mod, "acquire_single_instance", lambda: pytest.fail("清除模式不應啟動程式"))
    app_dir = tmp_path / "Waysem" / "PassItDown"
    SettingsStore(app_dir=app_dir, secrets=fake).save(Settings(storage_dir=str(tmp_path / "紀錄"),
                                                               llm={"type": "gemini", "model": "m", "api_key": "K"}))
    monkeypatch.setattr(sys, "stdout", None)  # 模擬打包版沒有主控台：不得先導向 app.log
    assert main_mod.main(["--purge-user-data", "--app-dir", str(app_dir)]) == 0
    assert not app_dir.exists() and fake.data == {}


def test_installer_asks_default_no_and_skips_silent():
    text = ISS.read_text(encoding="utf-8-sig")
    assert "procedure CurUninstallStepChanged" in text and "usUninstall" in text
    assert "not UninstallSilent" in text and "MB_DEFBUTTON2" in text  # 靜默不問；預設按鈕是「否」
    assert "--purge-user-data" in text and "不會刪除：錄音紀錄" in text
