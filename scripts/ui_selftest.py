"""介面自動檢查：假後端起本機服務，以 Chrome DevTools Protocol（CDP）操作無頭 Chrome，走過主要互動。改介面後重跑。

用法：
  python scripts/ui_selftest.py              # 跑全部，結果印出並寫 results/ui_selftest.json
  python scripts/ui_selftest.py --keep       # 保留暫存設定與紀錄資料夾（除錯用）

驗證（真的 Chromium，不是 WebView2）：
  首次啟動跳精靈（預設視窗大小不需捲動）→ 精靈選「暫不設定」完成 → 錄音（Chrome 假麥克風）→ 拖檔 → 修正 → 複製全部
  → 勾選匯出 CSV → 設定頁每一類不需捲動、「瀏覽…」在一般瀏覽器隱藏 → 上傳 logo 與還原
驗不到（只有 pywebview／WebView2 視窗才有）：列印對話框、資料夾對話框、系統匣、關視窗縮小、WebView2 的麥克風權限。

需要 Chrome 與 websocket-client 套件，不用 Playwright／Selenium。
"""

from __future__ import annotations

import argparse
import dataclasses
import http.server
import itertools
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import uvicorn  # noqa: E402
import websocket  # noqa: E402

from app.models import ModelManager  # noqa: E402
from app.server import create_app  # noqa: E402
from app.service import Service  # noqa: E402
from app.settings import SettingsStore  # noqa: E402
from voice_core import Segment  # noqa: E402  匯入 app 後即可找到 voice-core（見 app/__init__.py）

CHROME = r"C:/Program Files/Google/Chrome/Application/chrome.exe"
OUT = PROJECT / "results" / "ui_selftest.json"
# 用常見筆電情境：1920×1080 開 125% 縮放＝有效 1536×864，扣工作列後視窗 1280×734（app/display.py），
# 再扣標題列與邊框的可視範圍。
VIEW_W, VIEW_H = 1264, 695
REPLY = json.dumps({
    "observed": {"text": "刀尖崩刃", "quote": "我看到刀尖崩刃"},
    "cause": {"text": "", "quote": ""},
    "action": {"text": "換刀", "quote": "我把刀換掉"},
    "outcome": {"text": "正常", "quote": "就正常了"},
}, ensure_ascii=False)


class MemSecrets(dict):
    def set(self, k, v):
        self[k] = v

    def delete(self, k):
        self.pop(k, None)


class FakeASR:
    """有分段時間（TimedTranscriber）：錄音約 3 秒，三段各約 1 秒，讓播放鈕有區間可測。"""
    name = "local:small"
    SEGMENTS = (Segment(0.0, 1.0, "我看到刀尖崩刃，"), Segment(1.0, 2.0, "我把刀換掉，"), Segment(2.0, 2.9, "就正常了。"))

    def transcribe(self, path, glossary):
        return self.transcribe_timed(path, glossary)[0]

    def transcribe_timed(self, path, glossary):
        return "".join(s.text for s in self.SEGMENTS), self.SEGMENTS


class FakeLLM:
    name = "fake-llm"

    def complete(self, prompt, timeout):
        return REPLY


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CDP:
    def __init__(self, ws_url: str) -> None:
        self.ws = websocket.create_connection(ws_url, timeout=30)
        self.ids = itertools.count(1)

    def call(self, method: str, **params):
        i = next(self.ids)
        self.ws.send(json.dumps({"id": i, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == i:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def js(self, expr: str):
        r = self.call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        if r.get("exceptionDetails"):
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description", r["exceptionDetails"]))
        return r.get("result", {}).get("value")

    def goto(self, url: str) -> None:
        self.call("Page.navigate", url=url)
        self.wait("document.readyState === 'complete'")

    def wait(self, cond: str, timeout: float = 15) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.js(f"!!({cond})"):
                    return True
            except RuntimeError:
                pass
            time.sleep(0.15)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="介面自動檢查（CDP）")
    parser.add_argument("--keep", action="store_true", help="保留暫存資料夾")
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="ui_selftest_"))
    port, cdp_port = free_port(), free_port()
    base = f"http://127.0.0.1:{port}"
    store = SettingsStore(app_dir=tmp / "設定", secrets=MemSecrets())

    def hook(c):
        llm = FakeLLM() if c.llm else None
        return dataclasses.replace(c, asr=FakeASR(), llm=llm)

    service = Service(store, config_hook=hook, models=ModelManager(checker=lambda n: n == "small", downloader=lambda n: None))
    service.settings.storage_dir = str(tmp / "紀錄")
    service.records.base = tmp / "紀錄"
    server = uvicorn.Server(uvicorn.Config(create_app(service, port), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)

    chrome = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", f"--remote-debugging-port={cdp_port}",
                               "--remote-allow-origins=*", f"--user-data-dir={tmp / 'chrome'}", "--no-first-run",
                               "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                               "--autoplay-policy=no-user-gesture-required",  # CDP 點擊不算使用者手勢；實機是真的點
                               "--window-size=1280,900", "about:blank"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))
        print(f"  {'✓' if ok else '✗'} {name}{('  ' + detail) if detail else ''}")

    def api(path: str):
        with urllib.request.urlopen(base + path, timeout=10) as r:
            return json.loads(r.read())

    try:
        ws_url = None
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json", timeout=1) as r:
                    pages = [t for t in json.loads(r.read()) if t.get("type") == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except OSError:
                time.sleep(0.1)
        cdp = CDP(ws_url)
        cdp.call("Page.enable")
        cdp.call("Browser.grantPermissions", origin=base,
                 permissions=["clipboardReadWrite", "clipboardSanitizedWrite", "audioCapture"])

        # 可視範圍比照 pywebview 預設視窗（main.py 1280×860 扣掉標題列與邊框）
        cdp.call("Emulation.setDeviceMetricsOverride", width=VIEW_W, height=VIEW_H, deviceScaleFactor=1, mobile=False)

        def overflow() -> str:
            """設定頁是否放得下：整頁不捲、內容區不捲、看得到的卡片底部不壓到儲存列。回傳空字串＝放得下。"""
            return cdp.js("""(() => {
                const bar = document.querySelector('.save-bar').getBoundingClientRect().top;
                const cards = [...document.querySelectorAll('.settings .card')].filter(c => getComputedStyle(c).display !== 'none');
                const bottom = Math.max(...cards.map(c => c.getBoundingClientRect().bottom));
                const p = document.querySelector('.panes'), d = document.scrollingElement, m = document.querySelector('.settings');
                const out = [];
                if (d.scrollHeight > innerHeight) out.push('整頁超出 ' + (d.scrollHeight - innerHeight) + 'px');
                if (p.scrollHeight > p.clientHeight + 1) out.push('內容區超出 ' + (p.scrollHeight - p.clientHeight) + 'px');
                if (m.scrollHeight > m.clientHeight + 1) out.push('版面超出 ' + (m.scrollHeight - m.clientHeight) + 'px');
                if (bottom > bar + 1) out.push('卡片壓到儲存列 ' + Math.round(bottom - bar) + 'px');
                return out.join('；'); })()""")

        print("== 首次啟動與精靈 ==")
        cdp.goto(base + "/")
        check("首次啟動自動跳到精靈", cdp.wait("location.href.includes('settings.html?wizard=1')"),
              cdp.js("location.pathname + location.search"))
        cdp.wait("document.querySelector('input[name=llm]:checked')")
        check("精靈隱藏進階區塊", cdp.js("getComputedStyle(document.getElementById('sec-storage')).display") == "none")
        cdp.wait("document.getElementById('models').rows.length > 0")
        whys = []
        for opt in ("gemini", "openai"):  # 兩個會展開子欄位的選項都量（OpenAI 相容另有建議規格一行，通常最高）
            cdp.js(f"document.querySelector('input[name=llm][value={opt}]').click()")
            why = overflow()
            if why:
                whys.append(f"{opt}：{why}")
        check(f"精靈在 {VIEW_W}×{VIEW_H} 不需捲動（Gemini、OpenAI 相容各自展開）", not whys, "｜".join(whys))
        cdp.js("document.querySelector('input[name=llm][value=none]').click()")
        cdp.js("document.getElementById('save').click()")
        check("精靈完成回主畫面", cdp.wait("location.pathname === '/ui/index.html'"))
        check("完成後不再是首次啟動", api("/v1/status")["first_run"] is False)

        # 之後改用假整理後端，讓紀錄有欄位可修正
        view = api("/v1/settings")
        view["llm"] = {"type": "openai", "base_url": "http://x/v1", "model": "m"}
        req = urllib.request.Request(base + "/v1/settings", data=json.dumps(view).encode(), method="PUT",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()

        print("== 錄音 ==")
        cdp.goto(base + "/ui/index.html")
        check("錄音按鈕顯示", cdp.wait("!document.getElementById('record').hidden"))
        cdp.js("document.getElementById('record').click()")
        check("錄音中顯示停止與秒數", cdp.wait("document.getElementById('record').textContent.includes('停止')"),
              cdp.js("document.getElementById('record').textContent"))
        time.sleep(3)
        cdp.js("document.getElementById('record').click()")
        cdp.wait("document.getElementById('record').textContent.includes('錄音')")
        ok = False
        for _ in range(60):
            recs = api("/v1/cases")
            if recs and recs[0]["result"]["status"] == "ok":
                ok = True
                break
            time.sleep(0.25)
        rec = recs[0] if recs else {}
        audio = (service.records.base / rec["id"] / rec["audio"]["copy"]) if ok and rec["audio"]["copy"] else None
        head = audio.read_bytes()[:4] if audio and audio.exists() else b""
        check("錄音上傳並完成處理", ok, rec.get("audio", {}).get("original_path", ""))
        check("錄到的是 webm（EBML 檔頭）且有內容", head == b"\x1a\x45\xdf\xa3" and audio.stat().st_size > 1000,
              f"{audio.stat().st_size if audio else 0} bytes")

        print("== 點原句播放 ==")
        if ok:
            cdp.goto("about:blank")
            cdp.goto(f"{base}/ui/index.html#{rec['id']}")
            shown = cdp.wait("document.querySelectorAll('[data-play]').length === 3")
            check("有區間與錄音副本的三欄都顯示「▶ 聽原句」", shown, str(cdp.js("document.querySelectorAll('[data-play]').length")))
            cdp.js("document.querySelector('[data-play=action]').click()")  # 處理欄：第 2 段 1.0～2.0 秒
            started = cdp.wait("document.querySelector('[data-play=action]').textContent.includes('停止') && player.currentTime >= 1.0")
            pos = cdp.js("player.currentTime")
            check("經本機 API 傳來的 webm 跳到原句所在段落開頭播放", started and pos < 1.9, f"currentTime={pos}")
            stopped = cdp.wait("document.querySelector('[data-play=action]').textContent.includes('聽原句') && player.paused")
            end_pos = cdp.js("player.currentTime")
            check("播到段落結尾自動停止、按鈕回復", stopped and 1.9 <= end_pos < 2.6, f"停在 {end_pos}")

        print("== 拖檔 ==")
        ids_before = {r["id"] for r in api("/v1/cases")}
        cdp.js("""(() => { const dt = new DataTransfer();
            dt.items.add(new File([new Uint8Array([1,2,3,4])], '拖進來.webm', {type: 'audio/webm'}));
            document.getElementById('drop').dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true})); })()""")
        ok, new = False, {}
        for _ in range(60):  # 用「新增的編號」找這筆，不假設它排第一（同一秒的錄音那筆可能排在前面）
            fresh = [r for r in api("/v1/cases") if r["id"] not in ids_before]
            if fresh and fresh[0]["result"]["status"] == "ok":
                ok, new = True, fresh[0]
                break
            time.sleep(0.25)
        check("拖檔建立紀錄並完成", ok, new.get("audio", {}).get("original_path", ""))
        rid = new["id"]

        print("== 修正與複製 ==")
        cdp.goto("about:blank")  # 同頁只改 #編號 不會重新載入，選中的紀錄不會換
        cdp.goto(f"{base}/ui/index.html#{rid}")
        cdp.wait("document.querySelector('[data-edit=observed]')")
        cdp.js("document.querySelector('[data-edit=observed]').click()")
        cdp.wait("document.getElementById('edit-box')")
        cdp.js("document.getElementById('edit-box').value = '刀尖崩了一角（自動測試修正）'")
        cdp.js("document.querySelector('[data-save=observed]').click()")
        check("修正後顯示「已人工修正」", cdp.wait("document.getElementById('detail').textContent.includes('已人工修正')"))
        got = api(f"/v1/cases/{rid}")
        check("API 存下修正、原值保留", got["edits"].get("observed", {}).get("text") == "刀尖崩了一角（自動測試修正）"
              and got["result"]["fields"]["observed"]["text"] == "刀尖崩刃")
        # 未提及的欄位也能人工補（REPLY 的 cause 為空 → 未提及）
        check("「未提及」欄位有「補上」按鈕",
              cdp.js("!!document.querySelector('.field.missing [data-edit=cause]')"))
        cdp.js("document.querySelector('[data-edit=cause]').click()")
        cdp.wait("document.getElementById('edit-box')")
        cdp.js("document.getElementById('edit-box').value = '進給太快（自動測試補上）'")
        cdp.js("document.querySelector('[data-save=cause]').click()")
        filled = cdp.wait("document.getElementById('detail').textContent.includes('人工補上')"
                          " && document.getElementById('detail').textContent.includes('原始整理：未提及')")
        check("補上後顯示內容、「人工補上」與原始為未提及", filled
              and api(f"/v1/cases/{rid}")["edits"].get("cause", {}).get("text") == "進給太快（自動測試補上）")
        cdp.js("document.querySelector('[data-copy-all]').click()")
        time.sleep(0.5)
        try:
            clip = cdp.js("navigator.clipboard.readText()")
            check("複製全部的內容正確（參考）", "刀尖崩了一角" in (clip or "") and "逐字稿" in (clip or ""), (clip or "")[:30])
        except RuntimeError as e:
            check("複製全部（無頭模式讀不到剪貼簿，略過）", True, str(e)[:60])

        print("== 勾選匯出 CSV ==")
        check("未勾選時匯出鈕停用", cdp.js("document.getElementById('export-csv').disabled") is True)
        cdp.js(f"document.querySelector('[data-check=\"{rid}\"]').click()")
        check("勾選後匯出鈕可按", cdp.wait("!document.getElementById('export-csv').disabled"))
        csv_ok = cdp.js(f"fetch('/v1/export.csv?ids={rid}').then(r => r.arrayBuffer()).then(b => new Uint8Array(b).slice(0,3).join(','))")
        check("CSV 下載內容帶 UTF-8 BOM", csv_ok == "239,187,191")
        check("列印按鈕存在", cdp.js("!!document.querySelector('[data-print]')"))

        print("== 重跑 ==")
        cdp.goto("about:blank")
        cdp.goto(f"{base}/ui/index.html#{rid}")
        cdp.wait("document.querySelector('[data-reextract]') && document.querySelector('[data-play]')")
        plays_before = cdp.js("document.querySelectorAll('[data-play]').length")
        check("有逐字稿與錄音副本：顯示「重新整理」「重新轉錄」",
              cdp.js("!!document.querySelector('[data-reextract]:not([disabled])') && !!document.querySelector('[data-retranscribe]')"))
        cdp.js("window.__conf = []; window.confirm = (m) => { window.__conf.push(m); return true; }")
        cdp.js("document.querySelector('[data-reextract]').click()")
        redone = False
        for _ in range(60):
            got = api(f"/v1/cases/{rid}")
            if not got["busy"] and got["result"]["status"] == "ok" and not got["edits"]:
                redone = True
                break
            time.sleep(0.25)
        conf = cdp.js("window.__conf")
        check("有人工修正時先跳確認（寫出欄數），確定後重新整理並清掉修正", redone and len(conf) == 1 and "2 欄人工修正" in conf[0],
              f"{conf}｜edits={got['edits']}")
        plays_ok = cdp.wait(f"document.querySelectorAll('[data-play]').length === {plays_before}"
                            " && !document.getElementById('detail').textContent.includes('已人工修正')")
        plays_after = cdp.js("document.querySelectorAll('[data-play]').length")
        check("重新整理後「▶ 聽原句」仍在", plays_ok, f"{plays_after}／{plays_before}")

        view = api("/v1/settings")
        view["auto_extract"] = False
        req = urllib.request.Request(base + "/v1/settings", data=json.dumps(view).encode(), method="PUT",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
        ids_before = {r["id"] for r in api("/v1/cases")}
        cdp.js("""(() => { const dt = new DataTransfer();
            dt.items.add(new File([new Uint8Array([5,6,7,8])], '只轉錄.webm', {type: 'audio/webm'}));
            document.getElementById('drop').dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true})); })()""")
        only = {}
        for _ in range(60):
            fresh = [r for r in api("/v1/cases") if r["id"] not in ids_before]
            if fresh and not fresh[0]["busy"] and fresh[0]["result"]["status"] != "queued":
                only = fresh[0]
                break
            time.sleep(0.25)
        check("關掉自動整理：拖進來只轉錄、標「未整理：這筆只轉錄」",
              only.get("result", {}).get("error") == "未整理：這筆只轉錄" and only["result"]["transcript"]["text"],
              str(only.get("result", {}).get("error")))
        if only:
            cdp.wait(f"document.querySelector('[data-check=\"{only['id']}\"]')")
            check("未勾選時「整理勾選」停用", cdp.js("document.getElementById('extract-checked').disabled") is True)
            cdp.js(f"document.querySelector('[data-check=\"{only['id']}\"]').click()")
            cdp.js("window.__conf = []; document.getElementById('extract-checked').click()")
            done = False
            for _ in range(60):
                got = api(f"/v1/cases/{only['id']}")
                if not got["busy"] and got["result"]["status"] == "ok":
                    done = True
                    break
                time.sleep(0.25)
            check("勾選後按「整理勾選」→ 那筆整理完成、沒有人工修正就不跳確認", done and cdp.js("window.__conf.length") == 0,
                  f"{got['result']['status']}｜確認 {cdp.js('window.__conf.length')} 次")
        cdp.goto(base + "/ui/settings.html")
        cdp.wait("document.querySelector('input[name=llm]:checked')")
        check("設定頁的「錄音進來就自動整理」反映目前設定（關）", cdp.js("document.getElementById('auto-extract').checked") is False)
        view["auto_extract"] = True
        req = urllib.request.Request(base + "/v1/settings", data=json.dumps(view).encode(), method="PUT",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()

        print("== 設定頁 ==")
        cdp.goto(base + "/ui/settings.html")
        cdp.wait("document.querySelector('input[name=llm]:checked')")
        check("一般瀏覽器不顯示「瀏覽…」", cdp.js("[...document.querySelectorAll('.browse')].every(b => b.hidden)"))
        cdp.js("document.querySelector('input[name=llm][value=openai]').click()")  # 展開後最高（含建議規格）
        cdp.js("document.querySelector('input[name=asr][value=openai]').click(); document.querySelector('details.adv').open = true")
        cdp.js("document.getElementById('tpl-new').click()")  # 模板編輯器打開＝最高的情況
        cdp.wait("document.getElementById('models').rows.length > 0")
        too_tall = []
        for pane in ("sec-llm", "sec-asr", "sec-template", "sec-storage", "sec-logo"):
            cdp.js(f"document.querySelector('#set-nav [data-pane={pane}]').click()")
            shown = cdp.js(f"[...document.querySelectorAll('.settings .card')].filter(c => getComputedStyle(c).display !== 'none').map(c => c.id).join()")
            why = overflow() if shown == pane else f"顯示的是 {shown}"
            if why:
                too_tall.append(f"{pane}：{why}")
        check(f"設定頁五類各自在 {VIEW_W}×{VIEW_H} 不需捲動（展開最多內容）", not too_tall, "｜".join(too_tall))
        cdp.call("Page.reload")
        cdp.wait("document.readyState === 'complete' && document.querySelector('input[name=llm]:checked')")

        def dest_for(url: str) -> str:
            return cdp.js(f"""(() => {{ const i = document.getElementById('openai-url'); i.value = {json.dumps(url)};
                i.dispatchEvent(new Event('input')); return document.getElementById('openai-dest').textContent; }})()""")

        cloud, local = dest_for("https://api.openai.com/v1"), dest_for("http://localhost:11434/v1")
        lan = dest_for("http://192.168.1.20:11434/v1")
        check("OpenAI 相容：雲端網址標示逐字稿會送出", "雲端" in cloud and "api.openai.com" in cloud, cloud)
        check("OpenAI 相容：本機與內網位址標示不離開", "地端" in local and "地端" in lan, f"{local}｜{lan}")

        # 錄音去向：整理方式裡的三句話跟著轉錄模型的選擇變
        audio_js = "['audio-dest', 'audio-dest-none', 'audio-dest-gemini'].map(i => document.getElementById(i).textContent).join('｜')"

        def audio_for(kind: str, url: str = "") -> str:
            cdp.js(f"""(() => {{ document.querySelector('input[name=asr][value={kind}]').click();
                const i = document.getElementById('asr-url'); i.value = {json.dumps(url)}; i.dispatchEvent(new Event('input')); }})()""")
            return cdp.js(audio_js)

        in_local, in_lan = audio_for("local"), audio_for("openai", "http://192.168.1.20:8000/v1")
        in_cloud, in_empty = audio_for("openai", "https://asr.example.com/v1"), audio_for("openai")
        back = audio_for("local")
        check("本機轉錄：寫錄音不送出，切走再切回仍相同",
              "錄音檔不會送出" in in_local and "錄音不送出" in in_local and back == in_local, in_local)
        check("遠端轉錄（地端位址）：三處都寫錄音會送到該位址",
              in_lan.count("錄音檔會送到 192.168.1.20") == 3 and "地端" in in_lan and "不會送出" not in in_lan, in_lan)
        check("遠端轉錄（雲端位址）：三處都寫錄音會送到該位址",
              in_cloud.count("錄音檔會送到 asr.example.com") == 3 and "不離開" not in in_cloud and "不會送出" not in in_cloud, in_cloud)
        check("遠端轉錄、位址還沒填：不寫錄音不送出", "不會送出" not in in_empty and "不送出" not in in_empty, in_empty)

        # 地端模型清單：假的地端 OpenAI 相容服務；另包住網頁的 fetch，記下送出的模型查詢
        hits: list[str] = []

        class FakeModels(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                body = json.dumps({"object": "list", "data": [{"id": "qwen2.5:7b"}, {"id": "gemma3:4b"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModels)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        cdp.js("""window.__mq = []; const f0 = window.fetch; window.fetch = (u, o) => {
            if (String(u).includes('/v1/llm/models')) window.__mq.push(JSON.parse(o.body).base_url); return f0(u, o); }""")
        state_js = "document.getElementById('openai-models-state').textContent"
        cdp.js(f"""(() => {{ const i = document.getElementById('openai-url'); i.value = 'http://127.0.0.1:{fake.server_port}/v1';
            document.getElementById('openai-refresh').click(); }})()""")
        listed = cdp.wait("document.getElementById('openai-models').options.length === 2")
        check("地端位址：列出已安裝的模型（OpenAI 相容 /models）", listed and "/v1/models" in hits, f"{cdp.js(state_js)}｜{hits}")
        cdp.js("""(() => { const i = document.getElementById('openai-url'); i.value = 'https://api.openai.com/v1';
            i.dispatchEvent(new Event('input')); document.getElementById('openai-refresh').click(); })()""")
        time.sleep(1.2)  # 超過 600 ms 的輸入延遲
        sent = cdp.js("window.__mq")
        cloud_state = cdp.js(state_js)
        check("雲端位址：網頁不發出模型查詢、清單清空", not any("openai.com" in u for u in sent) and "雲端位址不自動查詢模型" in cloud_state
              and cdp.js("document.getElementById('openai-models').options.length") == 0, f"{cloud_state}｜{sent}")
        fake.shutdown()
        png = PROJECT / "app" / "ui" / "assets" / "tray.png"
        doc = cdp.call("DOM.getDocument")
        node = cdp.call("DOM.querySelector", nodeId=doc["root"]["nodeId"], selector="#logo-file")
        cdp.call("DOM.setFileInputFiles", files=[str(png)], nodeId=node["nodeId"])
        cdp.wait("document.getElementById('save-msg').textContent.includes('logo')")
        with urllib.request.urlopen(base + "/v1/branding/logo", timeout=5) as r:
            custom = r.read()
        check("上傳 logo 後換成新圖", custom == png.read_bytes())
        cdp.js("document.getElementById('logo-reset').click()")
        cdp.wait("document.getElementById('save-msg').textContent.includes('還原')")
        with urllib.request.urlopen(base + "/v1/branding/logo", timeout=5) as r:
            restored = r.read()
        check("還原後回微兆 logo", restored == (PROJECT / "app" / "ui" / "assets" / "wordmark_zh.png").read_bytes())

        # 金鑰屬於別的服務：畫面說明不會送出；同一個服務才顯示「留空＝不變」
        states_js = "['gemini', 'openai', 'asr'].map(k => document.getElementById(k + '-key').placeholder + '／' + document.getElementById(k + '-key-state').textContent)"
        store.set_key("llm", "UI-TEST-KEY", "gemini")
        store.set_key("asr", "UI-TEST-ASR-KEY", "https://a-long-service-name.example.com:8443")
        cdp.call("Page.reload")
        cdp.wait("document.readyState === 'complete' && document.querySelector('input[name=llm]:checked')")
        cdp.wait("!document.querySelector('.clear-key[data-slot=asr]').hidden")
        st = cdp.js(states_js)
        check("Gemini 的金鑰：Gemini 欄顯示已設定，其他服務欄寫不會送出",
              st[0].startswith("已設定") and st[1].startswith("／已存的是 Gemini 的金鑰，不會送給這個服務"), str(st))
        same = cdp.js(f"""(() => {{ const i = document.getElementById('asr-url');
            i.value = 'https://A-long-service-name.example.com:8443/v2'; i.dispatchEvent(new Event('input')); return {states_js}[2]; }})()""")
        check("轉錄位址改成金鑰所屬的服務：顯示已設定", same.startswith("已設定") and same.endswith("／"), same)
        cdp.js("document.querySelector('input[name=llm][value=openai]').click(); document.querySelector('input[name=asr][value=openai]').click()")
        cdp.js("(() => { const i = document.getElementById('asr-url'); i.value = 'https://another-long-service.example.com/v1'; i.dispatchEvent(new Event('input')); })()")
        whys = []
        for pane in ("sec-llm", "sec-asr"):
            cdp.js(f"document.querySelector('#set-nav [data-pane={pane}]').click()")
            if why := overflow():
                whys.append(f"{pane}：{why}")
        check("顯示金鑰歸屬與錄音去向說明後仍不需捲動", not whys, "｜".join(whys))

        # 清除金鑰：有存金鑰才顯示按鈕；按下後從認證管理員刪除、按鈕收起；多了按鈕仍放得下
        store.secrets.set("llm", "UI-TEST-KEY")  # 沒有所屬紀錄的舊格式
        store.secrets.set("asr", "UI-TEST-ASR-KEY")
        cdp.call("Page.reload")
        cdp.wait("document.readyState === 'complete' && document.querySelector('input[name=llm]:checked')")
        cdp.wait("!document.querySelector('.clear-key[data-slot=asr]').hidden")
        shown_js = "[...document.querySelectorAll('.clear-key')].filter(b => !b.hidden).map(b => b.dataset.slot).join()"
        check("有存金鑰時顯示「清除」（整理兩處、轉錄一處）", cdp.js(shown_js) == "llm,llm,asr", cdp.js(shown_js))
        st = cdp.js(states_js)
        check("舊版留下、無法確認歸屬的金鑰：請使用者重新貼上", all("無法確認屬於哪個服務" in s and "重新貼上" in s for s in st), str(st))
        cdp.js("document.querySelector('input[name=llm][value=openai]').click(); document.querySelector('input[name=asr][value=openai]').click()")
        whys = []
        for pane in ("sec-llm", "sec-asr"):
            cdp.js(f"document.querySelector('#set-nav [data-pane={pane}]').click()")
            if why := overflow():
                whys.append(f"{pane}：{why}")
        check("顯示「清除」按鈕後整理與轉錄兩區仍不需捲動", not whys, "｜".join(whys))
        cdp.js("document.querySelector('#set-nav [data-pane=sec-llm]').click(); window.confirm = () => true")
        cdp.js("document.querySelector('.clear-key[data-slot=llm]:not([hidden])').click()")
        cleared = cdp.wait("document.getElementById('save-msg').textContent.includes('已清除')")
        after, note = cdp.js(shown_js), cdp.js("document.getElementById('save-msg').textContent")
        check("按「清除」後金鑰刪除、按鈕收起、轉錄金鑰不受影響",
              cleared and store.secrets.get("llm") is None and store.secrets.get("asr") == "UI-TEST-ASR-KEY"
              and after == "asr", f"{after}｜{note}")
    finally:
        chrome.terminate()
        server.should_exit = True
        service.close()
        time.sleep(0.5)
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(ok for _, ok, _ in results)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "passed": passed, "total": len(results),
                               "results": [{"name": n, "ok": o, "detail": d} for n, o, d in results]},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n通過 {passed}/{len(results)}；結果：{OUT}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
