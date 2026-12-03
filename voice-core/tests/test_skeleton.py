"""冒煙測試：公開名稱可匯入、內建模板與結果型別可用。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import voice_core  # noqa: E402
from voice_core import (  # noqa: E402
    LLM,
    MAINTENANCE_4,
    CaseResult,
    Config,
    FieldValue,
    Template,
    Transcriber,
    Transcript,
)


def test_public_names():
    for name in voice_core.__all__:
        assert hasattr(voice_core, name), name


def test_maintenance_4():
    assert isinstance(MAINTENANCE_4, Template)
    assert [f.key for f in MAINTENANCE_4.fields] == ["observed", "cause", "action", "outcome"]
    assert MAINTENANCE_4.builtin
    assert "T7" not in MAINTENANCE_4.glossary  # 個別工廠的刀號不進通用預設


def test_config_defaults():
    c = Config()
    assert c.llm is None  # 不設預設整理後端
    assert c.template is MAINTENANCE_4


def test_result_types_frozen():
    r = CaseResult(
        status="extract_skipped",
        transcript=Transcript("測試", "local:small", 1.0),
        fields={},
        missing=(),
        dropped=(),
        template="維修四欄",
        error=None,
        at="2026-11-25T00:00:00",
    )
    try:
        r.status = "ok"  # type: ignore[misc]
    except Exception:
        pass
    else:
        raise AssertionError("CaseResult 應不可變")
    assert FieldValue("a", "b").quote == "b"


def test_protocols_runtime_checkable():
    class Dummy:
        name = "dummy"

        def transcribe(self, path, glossary):
            return ""

        def complete(self, prompt, timeout):
            return ""

    assert isinstance(Dummy(), Transcriber)
    assert isinstance(Dummy(), LLM)
