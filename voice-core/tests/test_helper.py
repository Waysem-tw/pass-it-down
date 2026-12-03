"""VoiceHelper：連送三段依序完成；未設後端→extract_skipped；
錯金鑰→extract_failed 且保留逐字稿；排隊中改設定，舊工作用舊設定完成。"""

import json
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from voice_core import (MAINTENANCE_4, TRANSCRIBE_ONLY, Config, Field, Segment, Template,  # noqa: E402
                        TranscribeError, Transcript, VoiceHelper)
from voice_core.asr import LocalWhisper, OpenAITranscriber  # noqa: E402
from voice_core.llm import GeminiLLM, OpenAICompatLLM  # noqa: E402

TEXT = "我看到刀尖崩刃。應該是進給太快。我把進給調低。試切正常了。"
GOOD_JSON = json.dumps({
    "observed": {"text": "刀尖崩刃", "quote": "我看到刀尖崩刃"},
    "cause": {"text": "進給太快", "quote": "應該是進給太快"},
    "action": {"text": "調低進給", "quote": "我把進給調低"},
    "outcome": {"text": "試切正常", "quote": "試切正常了"},
}, ensure_ascii=False)


class FakeASR:
    def __init__(self, name="fake-asr", delay=0.05, fail=False, gate: threading.Event | None = None):
        self.name, self.delay, self.fail, self.gate = name, delay, fail, gate
        self.calls, self.active, self.max_active = [], 0, 0
        self.glossaries = []
        self._lock = threading.Lock()
        self.warmed = 0

    def warm_up(self):
        self.warmed += 1

    def transcribe(self, path, glossary):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.gate is not None:
                self.gate.wait(5)
            time.sleep(self.delay)
            self.calls.append(Path(path).name)
            self.glossaries.append(tuple(glossary))
            if self.fail:
                raise RuntimeError("解碼失敗")
            return TEXT
        finally:
            with self._lock:
                self.active -= 1


class FakeLLM:
    def __init__(self, reply=GOOD_JSON, name="fake-llm", error=None):
        self.reply, self.name, self.error = reply, name, error
        self.prompts = []

    def complete(self, prompt, timeout):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.reply


@pytest.fixture
def audio(tmp_path):
    paths = []
    for i in range(3):
        p = tmp_path / f"錄音{i}.webm"
        p.write_bytes(b"x")
        paths.append(p)
    return paths


@pytest.fixture
def helpers():
    made = []
    yield made
    for h in made:
        h.close(wait=True)


def _helper(helpers, **kw):
    h = VoiceHelper(Config(**kw))
    helpers.append(h)
    return h


# ---- 完成條件 1：連送三段依序完成 ----

def test_three_submissions_run_in_order_one_at_a_time(helpers, audio):
    asr = FakeASR(delay=0.1)
    h = _helper(helpers, asr=asr, llm=FakeLLM())
    futures = [h.submit(p) for p in audio]
    results = [f.result(5) for f in futures]
    assert asr.calls == [p.name for p in audio]
    assert asr.max_active == 1
    assert all(r.status == "ok" for r in results)
    assert h.status()["queue"] == 0


def test_process_from_many_threads_never_overlaps(helpers, audio):
    asr = FakeASR(delay=0.05)
    h = _helper(helpers, asr=asr, llm=None)
    threads = [threading.Thread(target=h.process, args=(audio[i % 3],)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(asr.calls) == 6 and asr.max_active == 1


# ---- 完成條件 2：未設後端 → extract_skipped ----

def test_no_llm_gives_extract_skipped_with_transcript(helpers, audio):
    r = _helper(helpers, asr=FakeASR(), llm=None).process(audio[0])
    assert r.status == "extract_skipped"
    assert r.transcript is not None and r.transcript.text == TEXT and r.transcript.backend == "fake-asr"
    assert r.fields == {} and r.error == "未整理：尚未設定整理後端"


# ---- 完成條件 3：錯金鑰 → extract_failed 且保留逐字稿 ----

def test_wrong_key_gives_extract_failed_and_keeps_transcript(helpers, audio):
    body = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}}
    bad = GeminiLLM("gemini-2.5-pro", "wrong-key", transport=httpx.MockTransport(lambda r: httpx.Response(400, json=body)))
    r = _helper(helpers, asr=FakeASR(), llm=bad).process(audio[0])
    assert r.status == "extract_failed"
    assert r.transcript is not None and r.transcript.text == TEXT
    assert "HTTP 400" in r.error and "wrong-key" not in r.error


# ---- 完成條件 4：排隊中改設定，舊工作用舊設定完成 ----

def test_reconfigure_while_queued_old_jobs_use_old_config(helpers, audio):
    gate = threading.Event()
    asr = FakeASR(gate=gate)
    h = _helper(helpers, asr=asr, llm=None)
    first, second = h.submit(audio[0]), h.submit(audio[1])  # 第一筆卡在 gate、第二筆排隊
    time.sleep(0.05)
    llm = FakeLLM()
    h.reconfigure(Config(asr=asr, llm=llm))
    third = h.submit(audio[2])
    gate.set()
    assert first.result(5).status == "extract_skipped"
    assert second.result(5).status == "extract_skipped"  # 排隊中，用舊設定
    assert third.result(5).status == "ok"  # 改設定後送的，用新設定
    assert len(llm.prompts) == 1


def test_reconfigure_bad_config_keeps_old(helpers, audio):
    h = _helper(helpers, asr=FakeASR(), llm=None)
    with pytest.raises(ValueError):
        h.reconfigure(Config(asr="cloud:xyz"))
    assert h.process(audio[0]).status == "extract_skipped"


# ---- 其他行為 ----

def test_transcribe_failure_paths(helpers, audio, tmp_path):
    h = _helper(helpers, asr=FakeASR(fail=True), llm=FakeLLM())
    r = h.process(audio[0])
    assert r.status == "transcribe_failed" and r.transcript is None and "解碼失敗" in r.error
    with pytest.raises(TranscribeError):
        h.transcribe(audio[0])
    with pytest.raises(TranscribeError, match="找不到錄音檔"):
        h.transcribe(tmp_path / "不存在.wav")
    assert h.process(tmp_path / "不存在.wav").status == "transcribe_failed"


def test_transcribe_returns_transcript(helpers, audio):
    t = _helper(helpers, asr=FakeASR(), llm=None).transcribe(audio[0])
    assert t.text == TEXT and t.backend == "fake-asr" and t.seconds >= 0


class TimedFakeASR(FakeASR):
    """有分段時間的自訂後端（TimedTranscriber）：每句一段、各 2 秒。"""

    def transcribe_timed(self, path, glossary):
        parts = [p + "。" for p in TEXT.split("。") if p]
        segs = tuple(Segment(i * 2.0, i * 2.0 + 2.0, p) for i, p in enumerate(parts))
        return self.transcribe(path, glossary), segs


def test_timed_backend_gives_segments_and_field_spans(helpers, audio):
    """有分段的後端 → 逐字稿帶分段、每欄帶原句所在段落區間。"""
    r = _helper(helpers, asr=TimedFakeASR(), llm=FakeLLM()).process(audio[0])
    assert r.status == "ok" and len(r.transcript.segments) == 4
    assert {k: v.span for k, v in r.fields.items()} == {
        "observed": (0.0, 2.0), "cause": (2.0, 4.0), "action": (4.0, 6.0), "outcome": (6.0, 8.0)}


def test_text_only_backend_still_works_without_spans(helpers, audio):
    """只回文字的自訂後端照常可用，只是沒有分段與區間。"""
    r = _helper(helpers, asr=FakeASR(), llm=FakeLLM()).process(audio[0])
    assert r.status == "ok" and r.transcript.segments == ()
    assert all(v.span is None for v in r.fields.values())
    assert all(v.span is None for v in _helper(helpers, asr=FakeASR(), llm=FakeLLM()).extract(TEXT).fields.values())


# ---- 只轉錄、拿既有逐字稿重新整理 ----

def test_submit_transcribe_only_skips_llm(helpers, audio):
    """VC-1：extract=False 只轉錄；經同一佇列；結果形狀與一般送件相同（status＋transcript）。"""
    llm = FakeLLM()
    h = _helper(helpers, asr=TimedFakeASR(), llm=llm)
    r = h.submit(audio[0], extract=False).result(5)
    assert r.status == "extract_skipped" and r.error == TRANSCRIBE_ONLY
    assert r.transcript.text == TEXT and len(r.transcript.segments) == 4 and r.fields == {}
    assert llm.prompts == [] and h.status()["queue"] == 0


def test_submit_transcribe_only_failure_is_transcribe_failed(helpers, audio):
    r = _helper(helpers, asr=FakeASR(fail=True), llm=FakeLLM()).process(audio[0], extract=False)
    assert r.status == "transcribe_failed" and r.transcript is None


def test_submit_transcript_reextracts_keeping_segments(helpers, audio):
    """VC-2：給 Transcript → 不再轉錄、只整理；segments／backend／seconds 原樣，欄位有 span。"""
    first = _helper(helpers, asr=TimedFakeASR(), llm=None).process(audio[0])
    assert first.status == "extract_skipped"
    asr = TimedFakeASR()
    h = _helper(helpers, asr=asr, llm=FakeLLM())
    r = h.submit(first.transcript).result(5)
    assert asr.calls == []  # 沒有再轉錄
    assert r.status == "ok" and r.transcript is first.transcript
    assert r.transcript.backend == "fake-asr" and r.transcript.seconds == first.transcript.seconds
    assert {k: v.span for k, v in r.fields.items()} == {
        "observed": (0.0, 2.0), "cause": (2.0, 4.0), "action": (4.0, 6.0), "outcome": (6.0, 8.0)}


def test_submit_transcript_runs_in_queue_order(helpers, audio):
    """重新整理和轉錄排同一條佇列，依送件順序完成、計入排隊數。"""
    gate = threading.Event()
    order = []
    llm = FakeLLM()
    h = _helper(helpers, asr=FakeASR(gate=gate), llm=llm)
    f1 = h.submit(audio[0])  # 卡在 gate
    f2 = h.submit(Transcript(text=TEXT, backend="old", seconds=1.0))
    f1.add_done_callback(lambda _f: order.append("audio"))
    f2.add_done_callback(lambda _f: order.append("transcript"))
    assert h.status()["queue"] == 2
    gate.set()
    assert f1.result(5).status == "ok" and f2.result(5).status == "ok"
    assert order == ["audio", "transcript"]


def test_submit_transcript_extract_failure_keeps_transcript(helpers):
    t = Transcript(text=TEXT, backend="local:small", seconds=3.0)
    r = _helper(helpers, asr=FakeASR(), llm=FakeLLM(error=TimeoutError("太慢"))).process(t)
    assert r.status == "extract_failed" and r.transcript is t and "TimeoutError" in r.error


def test_submit_transcript_without_llm_is_skipped(helpers):
    t = Transcript(text=TEXT, backend="local:small", seconds=3.0)
    r = _helper(helpers, asr=FakeASR(), llm=None).process(t)
    assert r.status == "extract_skipped" and r.error == "未整理：尚未設定整理後端" and r.transcript is t


def test_submit_transcript_with_extract_false_is_value_error(helpers):
    h = _helper(helpers, asr=FakeASR(), llm=FakeLLM())
    with pytest.raises(ValueError):
        h.submit(Transcript(text=TEXT, backend="x", seconds=0.0), extract=False)
    assert h.status()["queue"] == 0  # 當場報錯、沒有排隊


class ReleasableASR(FakeASR):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.released = 0

    def release(self):
        self.released += 1


def test_reconfigure_releases_old_asr_after_queued_jobs(helpers, audio):
    """換轉錄後端時舊模型要釋放，但排在已排隊的工作之後；同一後端不釋放。"""
    gate = threading.Event()
    old = ReleasableASR(name="local:small", gate=gate)
    h = _helper(helpers, asr=old, llm=None)
    queued = h.submit(audio[0])  # 卡在 gate，代表還有舊設定的工作在跑
    same = ReleasableASR(name="local:small")
    h.reconfigure(Config(asr=same, llm=None))  # 同名＝同一份共用模型：不釋放
    h.reconfigure(Config(asr=ReleasableASR(name="local:medium"), llm=None))
    time.sleep(0.1)
    assert old.released == 0 and same.released == 0  # 舊工作還沒跑完，不能先釋放
    gate.set()
    assert queued.result(5).status == "extract_skipped"
    for _ in range(50):
        if same.released:
            break
        time.sleep(0.02)
    # 釋放的是換掉當下那個後端（同名者共用同一份模型，釋放哪個都等於釋放這份）；只釋放一次、不算排隊
    assert same.released == 1 and old.released == 0 and h.status()["queue"] == 0


def test_glossary_from_template_reaches_asr(helpers, audio):
    asr = FakeASR()
    tpl = Template("巡檢", "巡檢紀錄", (Field("eq", "設備", "設備"),), glossary=("空壓機",))
    _helper(helpers, asr=asr, llm=None, template=tpl).process(audio[0])
    assert asr.glossaries == [("空壓機",)]


def test_extract_ok_and_quote_check_applied(helpers):
    reply = json.loads(GOOD_JSON)
    reply["cause"] = {"text": "主軸老化", "quote": "主軸老化了"}  # 逐字稿沒有
    h = _helper(helpers, asr=FakeASR(), llm=FakeLLM(json.dumps(reply, ensure_ascii=False)))
    r = h.extract(TEXT)
    assert r.status == "ok" and r.dropped == ("cause",) and r.fields["observed"].text == "刀尖崩刃"
    assert r.transcript.backend == "input" and r.template == MAINTENANCE_4.name


@pytest.mark.parametrize(
    "llm, transcript, error",
    [
        (FakeLLM(reply="抱歉我無法回答"), TEXT, "無法解析"),
        (FakeLLM(reply=None), TEXT, "無法解析"),  # 自訂後端回了非字串
        (FakeLLM(error=TimeoutError("太慢")), TEXT, "TimeoutError"),
        (FakeLLM(), "   ", "逐字稿是空的"),
    ],
)
def test_extract_failures(helpers, llm, transcript, error):
    r = _helper(helpers, asr=FakeASR(), llm=llm).extract(transcript)
    assert r.status == "extract_failed" and error in r.error


def test_warm_up_runs_in_queue_and_updates_status(helpers):
    asr = FakeASR()
    h = _helper(helpers, asr=asr, llm=None)
    assert h.status()["asr_state"] == "未載入"
    h.warm_up()
    for _ in range(100):
        if h.status()["asr_state"].startswith("已載入"):
            break
        time.sleep(0.02)
    assert asr.warmed == 1 and h.status()["asr_state"].startswith("已載入")


def test_warm_up_failure_is_status_only(helpers):
    class Bad(FakeASR):
        def warm_up(self):
            raise OSError("模型不在快取")

    h = _helper(helpers, asr=Bad(), llm=None)
    h.warm_up()
    for _ in range(100):
        if "預熱失敗" in h.status()["asr_state"]:
            break
        time.sleep(0.02)
    assert "預熱失敗：OSError" in h.status()["asr_state"]


def test_status_and_close(helpers, audio):
    h = _helper(helpers, asr=FakeASR(), llm=FakeLLM())
    s = h.status()
    assert s == {"asr": "fake-asr", "asr_state": "未載入", "llm": "fake-llm", "template": "維修四欄", "queue": 0, "closed": False}
    h.close(wait=True)
    assert h.status()["closed"] is True
    with pytest.raises(RuntimeError, match="已關閉"):
        h.submit(audio[0])


# ---- Config ----

def test_config_from_dict_resolves_backends(monkeypatch):
    monkeypatch.setenv("TEST_GEMINI_KEY", "k-123")
    c = Config.from_dict({
        "asr": {"type": "openai", "base_url": "http://localhost:8000/v1"},
        "llm": {"type": "gemini", "model": "gemini-2.5-flash", "api_key_env": "TEST_GEMINI_KEY"},
        "template": MAINTENANCE_4.to_dict(),
        "timeout": 30,
    })
    assert c.template == MAINTENANCE_4 and c.timeout == 30.0
    h = VoiceHelper(c)
    try:
        assert h.status()["asr"] == "openai:http://localhost:8000/v1"
        assert h.status()["llm"] == "gemini:gemini-2.5-flash"
    finally:
        h.close()


def test_config_from_dict_defaults():
    c = Config.from_dict({})
    assert c.asr == "local:small" and c.llm is None and c.template == MAINTENANCE_4


@pytest.mark.parametrize(
    "d, match",
    [
        ({"asr": "cloud:x"}, "轉錄後端"),
        ({"asr": {"type": "azure"}}, "轉錄後端"),
        ({"asr": {"type": "openai"}}, "base_url"),
        ({"llm": {"type": "gemini", "api_key_env": "NO_SUCH_ENV_VAR_XYZ"}}, "NO_SUCH_ENV_VAR_XYZ"),
        ({"llm": {"type": "gemini"}}, "缺少金鑰"),
        ({"llm": {"type": "openai", "model": "m"}}, "base_url"),
        ({"llm": {"type": "claude"}}, "整理後端"),
        ({"timeout": -1}, "timeout"),
        ({"timeout": True}, "timeout"),
        ({"template": {"name": "x"}}, "context"),
        ({"model": "small"}, "不認得的欄位"),
        ("not a dict", "JSON 物件"),
    ],
)
def test_config_from_dict_errors(d, match):
    with pytest.raises(ValueError, match=match):
        Config.from_dict(d)  # type: ignore[arg-type]


def test_config_string_and_dict_local_and_openai_llm():
    h = VoiceHelper(Config(asr="local:medium", llm={"type": "openai", "base_url": "http://localhost:11434/v1", "model": "qwen2.5"}))
    try:
        assert h.status()["asr"] == "local:medium" and h.status()["llm"] == "openai:http://localhost:11434/v1:qwen2.5"
    finally:
        h.close()
    assert isinstance(VoiceHelper._build(Config(asr={"type": "local"})).asr, LocalWhisper)
    assert isinstance(VoiceHelper._build(Config(asr={"type": "openai", "base_url": "http://x/v1"})).asr, OpenAITranscriber)
    assert isinstance(VoiceHelper._build(Config(llm={"type": "openai", "base_url": "http://x/v1", "model": "m"})).llm, OpenAICompatLLM)


def test_config_asr_intro_passed_to_backends():
    snap = VoiceHelper._build(Config.from_dict({"asr": {"type": "local", "intro": "以下是機台現場師傅的口述"}}))
    assert snap.asr.intro == "以下是機台現場師傅的口述"
    snap = VoiceHelper._build(Config(asr={"type": "openai", "base_url": "http://x/v1", "intro": "以下是巡檢員的口述"}))
    assert snap.asr.intro == "以下是巡檢員的口述"
    assert VoiceHelper._build(Config()).asr.intro == "以下是口述內容"
    with pytest.raises(ValueError, match="intro"):
        Config.from_dict({"asr": {"type": "local", "intro": ""}})


def test_config_repr_masks_api_key():
    c = Config(llm={"type": "gemini", "api_key": "SECRET-KEY-1"}, asr={"type": "openai", "base_url": "http://x/v1", "api_key": "SECRET-KEY-2"})
    assert "SECRET-KEY" not in repr(c) and "***" in repr(c)


def test_bad_config_raises_at_construction():
    with pytest.raises(ValueError):
        VoiceHelper(Config(asr=123))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        VoiceHelper("local:small")  # type: ignore[arg-type]
