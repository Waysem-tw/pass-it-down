"""術語提示、全形標點、模型全行程共用、OpenAI 相容轉錄（以 MockTransport 模擬）。
不含真實音檔的轉錄測試（錄音不放進儲存庫）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from voice_core import Segment, TimedTranscriber, Transcriber  # noqa: E402
from voice_core import asr  # noqa: E402
from voice_core.asr import LocalWhisper, OpenAITranscriber, glossary_prompt, to_fullwidth  # noqa: E402

SECRET = "sk-test-SECRET-123"


def test_glossary_prompt():
    assert glossary_prompt(["刀具", " G54 ", ""]) == "以下是口述內容，繁體中文。用語：刀具、G54。"
    assert glossary_prompt([]) == "以下是口述內容，繁體中文。"


def test_glossary_prompt_custom_intro():
    assert glossary_prompt(["試切"], "以下是機台現場師傅的口述") == "以下是機台現場師傅的口述，繁體中文。用語：試切。"


def test_intro_on_backends(fake_whisper, audio):
    # 預設不變（預設措辭不憑單一錄音調整）
    assert LocalWhisper("small").intro == "以下是口述內容"
    w = LocalWhisper("small", intro="以下是機台現場師傅的口述。")  # 結尾標點去掉，避免「。，」
    w.transcribe("a.wav", ["試切"])
    assert w.load().calls[-1][1]["initial_prompt"] == "以下是機台現場師傅的口述，繁體中文。用語：試切。"
    for bad in ("", "  ", 3):
        with pytest.raises(ValueError):
            LocalWhisper("small", intro=bad)  # type: ignore[arg-type]

    seen = {}

    def handler(req):
        seen["body"] = req.read().decode("utf-8", errors="replace")
        return httpx.Response(200, json={"text": "好"})

    OpenAITranscriber("http://x/v1", transport=httpx.MockTransport(handler), intro="以下是巡檢員的口述").transcribe(str(audio), ["空壓機"])
    assert "以下是巡檢員的口述，繁體中文。用語：空壓機。" in seen["body"]


def test_to_fullwidth():
    assert to_fullwidth("換刀,試切?好!注意:主軸;") == "換刀，試切？好！注意：主軸；"


# ---- LocalWhisper：以假模型驗證共用與呼叫參數 ----

class FakeWhisper:
    created = 0

    def __init__(self, model, device, compute_type, local_files_only):
        FakeWhisper.created += 1
        self.args = (model, device, compute_type, local_files_only)
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append((audio, kw))
        return iter([SimpleNamespace(start=0.0, end=1.504, text=" 刀尖崩刃,"),
                     SimpleNamespace(start=1.504, end=3.2, text="換刀了? ")]), None


@pytest.fixture
def fake_whisper(monkeypatch):
    import faster_whisper

    FakeWhisper.created = 0
    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisper)
    monkeypatch.setattr(asr, "_MODELS", {})
    return FakeWhisper


def test_model_shared_across_instances(fake_whisper):
    a, b = LocalWhisper("small"), LocalWhisper("small")
    assert not a.loaded
    assert a.load() is b.load()
    assert fake_whisper.created == 1
    assert a.loaded and b.loaded
    LocalWhisper("medium").load()
    assert fake_whisper.created == 2  # 不同模型各一份


def test_release_drops_shared_model_and_reloads_on_demand(fake_whisper):
    w = LocalWhisper("small")
    w.load()
    assert w.loaded and fake_whisper.created == 1
    w.release()
    assert not w.loaded and asr._MODELS == {}  # 換模型後舊的不再佔記憶體
    w.release()  # 沒載入時呼叫也不出錯
    w.load()
    assert fake_whisper.created == 2  # 之後再用會重新載入


def test_loads_offline_and_lazily(fake_whisper):
    w = LocalWhisper("small")
    assert fake_whisper.created == 0  # 建構不載入
    assert w.load().args == ("small", "cpu", "int8", True)  # local_files_only=True


def test_transcribe_params_and_output(fake_whisper):
    w = LocalWhisper("small")
    text = w.transcribe("a.wav", ["刀具"])
    assert text == "刀尖崩刃，換刀了？"
    audio, kw = w.load().calls[-1]
    assert audio == "a.wav"
    assert kw == {"language": "zh", "initial_prompt": "以下是口述內容，繁體中文。用語：刀具。", "vad_filter": True, "beam_size": 5,
                  "word_timestamps": True}  # 逐字時間，用來把長段切成短句


def test_warm_up_runs_without_vad(fake_whisper):
    w = LocalWhisper("small")
    w.warm_up()
    audio, kw = w.load().calls[-1]
    assert len(audio) == 16000 and kw["vad_filter"] is False


def test_transcribe_timed_keeps_segments_consistent_with_text(fake_whisper):
    """分段逐段轉全形，串起來去頭尾空白＝transcribe() 的結果；時間取到小數兩位。"""
    w = LocalWhisper("small")
    text, segments = w.transcribe_timed("a.wav", ["刀具"])
    assert text == w.transcribe("a.wav", ["刀具"]) == "刀尖崩刃，換刀了？"
    assert segments == (Segment(0.0, 1.5, " 刀尖崩刃，"), Segment(1.5, 3.2, "換刀了？ "))
    assert "".join(s.text for s in segments).strip() == text


def _w(word, start, end):
    return SimpleNamespace(word=word, start=start, end=end)


def test_long_segment_split_into_clauses_by_word_times():
    """一段 30 秒在標點處切成短句；時間取短句第一字開始到最後一字結束；串起來不變。"""
    seg = SimpleNamespace(start=2.16, end=32.16, text=" 刀尖崩刃,我把進給調低。試切正常",
                          words=[_w(" 刀", 2.16, 2.4), _w("尖", 2.4, 2.6), _w("崩刃,", 2.6, 3.1),
                                 _w("我把", 18.08, 18.5), _w("進給", 18.5, 19.0), _w("調低。", 19.0, 19.7),
                                 _w("試切", 26.26, 26.9), _w("正常", 26.9, 29.36)])
    got = asr._split_clauses(seg)
    assert got == [Segment(2.16, 3.1, " 刀尖崩刃，"), Segment(18.08, 19.7, "我把進給調低。"), Segment(26.26, 29.36, "試切正常")]
    assert "".join(s.text for s in got) == to_fullwidth(seg.text)


def test_split_clauses_falls_back_to_whole_segment():
    whole = [Segment(0.0, 3.0, "刀尖崩刃，換刀")]
    no_words = SimpleNamespace(start=0.0, end=3.0, text="刀尖崩刃,換刀")
    assert asr._split_clauses(no_words) == whole  # 沒有逐字資料
    mismatch = SimpleNamespace(start=0.0, end=3.0, text="刀尖崩刃,換刀", words=[_w("刀尖", 0.0, 1.0), _w("換刀", 2.0, 3.0)])
    assert asr._split_clauses(mismatch) == whole  # 逐字串起來和段落文字不同：不冒險切


def test_spans_follow_clauses_end_to_end(monkeypatch):
    """切成短句後，VoiceHelper 算出的原句區間落在各自短句，不再全部從長段開頭。"""
    import faster_whisper

    from voice_core import Config, VoiceHelper

    class WordWhisper(FakeWhisper):
        def transcribe(self, audio, **kw):
            return iter([SimpleNamespace(start=2.16, end=32.16, text="我看到刀尖崩刃。應該是進給太快。", words=[
                _w("我看到", 2.16, 3.0), _w("刀尖崩刃。", 3.0, 5.0), _w("應該是", 18.0, 19.0), _w("進給太快。", 19.0, 21.0)])]), None

    monkeypatch.setattr(faster_whisper, "WhisperModel", WordWhisper)
    monkeypatch.setattr(asr, "_MODELS", {})
    reply = ('{"observed": {"text": "崩刃", "quote": "我看到刀尖崩刃"}, "cause": {"text": "進給快", "quote": "應該是進給太快"},'
             ' "action": {"text": "", "quote": ""}, "outcome": {"text": "", "quote": ""}}')
    llm = SimpleNamespace(name="fake", complete=lambda prompt, timeout: reply)
    h = VoiceHelper(Config(asr=LocalWhisper("small"), llm=llm))
    try:
        r = h.process(__file__)
    finally:
        h.close(wait=True)
    assert r.status == "ok"
    assert r.fields["observed"].span == (2.16, 5.0) and r.fields["cause"].span == (18.0, 21.0)


def test_timed_transcriber_is_optional_capability():
    assert isinstance(LocalWhisper("small"), TimedTranscriber)
    assert not isinstance(OpenAITranscriber("http://x/v1"), TimedTranscriber)  # 只回文字，照常是 Transcriber
    assert isinstance(OpenAITranscriber("http://x/v1"), Transcriber)


def test_local_whisper_is_transcriber():
    assert isinstance(LocalWhisper("small"), Transcriber)
    assert LocalWhisper("small").name == "local:small"
    with pytest.raises(ValueError):
        LocalWhisper("  ")


# ---- OpenAITranscriber ----

@pytest.fixture
def audio(tmp_path):
    p = tmp_path / "錄音.webm"
    p.write_bytes(b"fake-audio")
    return p


def _client(handler, key=SECRET, base="http://localhost:8000/v1/"):
    return OpenAITranscriber(base, api_key=key, transport=httpx.MockTransport(handler))


def test_openai_request_and_response(audio):
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = req.read()
        return httpx.Response(200, json={"text": " 主軸,進給 "})

    t = _client(handler)
    assert t.transcribe(str(audio), ["G54"]) == "主軸，進給"
    assert seen["url"] == "http://localhost:8000/v1/audio/transcriptions"
    assert seen["auth"] == f"Bearer {SECRET}"
    body = seen["body"].decode("utf-8", errors="replace")
    for part in ('name="model"', "whisper-1", 'name="language"', "zh", "用語：G54", 'name="file"', "fake-audio"):
        assert part in body, part
    assert t.name == "openai:http://localhost:8000/v1"


def test_openai_no_key_no_auth_header(audio):
    seen = {}

    def handler(req):
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, json={"text": "好"})

    _client(handler, key=None).transcribe(str(audio), [])
    assert seen["auth"] is None


def test_openai_http_error_does_not_leak_key(audio):
    t = _client(lambda req: httpx.Response(401, text="invalid api key"))
    with pytest.raises(RuntimeError) as e:
        t.transcribe(str(audio), [])
    assert "401" in str(e.value) and SECRET not in str(e.value)
    assert SECRET not in repr(t)


def test_openai_connection_error_does_not_leak_key(audio):
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(RuntimeError) as e:
        _client(handler).transcribe(str(audio), [])
    assert "連線失敗" in str(e.value) and SECRET not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__  # 不帶原始例外鏈


def test_openai_bad_response_shape(audio):
    with pytest.raises(RuntimeError, match="缺 text"):
        _client(lambda req: httpx.Response(200, json={"result": "x"})).transcribe(str(audio), [])


def test_openai_rejects_bad_base_url():
    with pytest.raises(ValueError):
        OpenAITranscriber("localhost:8000")
