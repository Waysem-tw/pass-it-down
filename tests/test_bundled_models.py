"""離線版安裝檔附帶的模型（安裝目錄 models/<名稱>）優先於 Hugging Face 快取。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import models  # noqa: E402
from app.models import ModelManager, bundled_dir, resolve_model  # noqa: E402
from app.settings import Settings, SettingsStore  # noqa: E402
from tests.test_settings import FakeSecrets  # noqa: E402


def test_no_bundle_in_dev():
    assert models.BUNDLED_ROOT is None  # 開發時不是打包版
    assert resolve_model("small") == "small"


def test_bundled_model_preferred(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "BUNDLED_ROOT", tmp_path / "models")
    (tmp_path / "models" / "small").mkdir(parents=True)
    assert bundled_dir("small") is None  # 沒有 model.bin 不算
    (tmp_path / "models" / "small" / "model.bin").write_bytes(b"x")
    assert bundled_dir("small") == tmp_path / "models" / "small"
    assert resolve_model("small") == str(tmp_path / "models" / "small")
    assert resolve_model("medium") == "medium"  # 沒附帶的照名稱走快取
    m = ModelManager(checker=lambda n: False, downloader=lambda n: None)
    assert m.state("small") == "ready" and m.state("medium") == "missing"


def test_to_config_uses_bundled_path(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "BUNDLED_ROOT", tmp_path / "models")
    (tmp_path / "models" / "small").mkdir(parents=True)
    (tmp_path / "models" / "small" / "model.bin").write_bytes(b"x")
    store = SettingsStore(app_dir=tmp_path / "設定", secrets=FakeSecrets())
    store.save(Settings(storage_dir=str(tmp_path / "紀錄")))
    config = store.to_config(store.load())
    assert config.asr["model"] == str(tmp_path / "models" / "small")
    assert store.load().asr["model"] == "small"  # 設定檔本身仍記名稱，不寫死安裝路徑
