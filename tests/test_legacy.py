"""舊版名稱（VoiceHelper）→ PassItDown 的資料搬遷。

一律用暫存資料夾、假金鑰庫、測試專用機碼，不碰本機真的設定、認證管理員與開機啟動項。
"""

import sys
import winreg
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import autostart  # noqa: E402
from app.legacy import migrate_legacy  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402

TEST_KEY = r"Software\Waysem\PassItDownLegacyTest\Run"


def test_moves_old_folder_and_keys(tmp_path):
    old_dir = tmp_path / "Waysem" / "VoiceHelper"
    old_dir.mkdir(parents=True)
    (old_dir / "settings.json").write_text("{}", encoding="utf-8")
    new, old = FakeSecrets(), FakeSecrets()
    old.set("llm", "OLD-KEY")
    notes = migrate_legacy(tmp_path / "Waysem" / "PassItDown", new, old)
    assert (tmp_path / "Waysem" / "PassItDown" / "settings.json").is_file() and not old_dir.exists()
    assert new.data == {"llm": "OLD-KEY"} and old.data == {}  # 舊名稱的金鑰搬完就刪
    assert len(notes) == 2


def test_keeps_new_data_when_both_exist(tmp_path):
    for name in ("VoiceHelper", "PassItDown"):
        d = tmp_path / "Waysem" / name
        d.mkdir(parents=True)
        (d / "settings.json").write_text(name, encoding="utf-8")
    new, old = FakeSecrets(), FakeSecrets()
    new.set("llm", "NEW-KEY")
    old.set("llm", "OLD-KEY")
    migrate_legacy(tmp_path / "Waysem" / "PassItDown", new, old)
    assert (tmp_path / "Waysem" / "PassItDown" / "settings.json").read_text(encoding="utf-8") == "PassItDown"
    assert (tmp_path / "Waysem" / "VoiceHelper").is_dir()  # 新的已存在：舊資料夾不動、不覆蓋
    assert new.data == {"llm": "NEW-KEY"} and old.data == {}  # 新金鑰不被舊的蓋掉，舊的仍清掉


def test_nothing_to_migrate(tmp_path):
    assert migrate_legacy(tmp_path / "Waysem" / "PassItDown", FakeSecrets(), FakeSecrets()) == []


@pytest.fixture
def test_key():
    yield TEST_KEY
    for path in (TEST_KEY, r"Software\Waysem\PassItDownLegacyTest"):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            pass


def test_remove_legacy_autostart_value(test_key):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, test_key, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, autostart.LEGACY_VALUE_NAME, 0, winreg.REG_SZ, '"C:\\old\\WaysemVoiceHelper.exe" --hidden')
    assert autostart.remove_legacy(test_key) is True
    assert autostart.remove_legacy(test_key) is False  # 已經沒有了
    assert autostart.VALUE_NAME == "WaysemPassItDown" and not autostart.is_enabled(test_key)
