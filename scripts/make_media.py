"""產生說明文件的截圖與操作示範影片。介面改版後重跑一次就會更新。

  python scripts/make_media.py               # 截圖、影片、動圖全部重做
  python scripts/make_media.py --shots-only  # 只重做截圖

畫面是真的介面（無頭 Chrome），轉錄與整理換成固定的示範資料：不需要模型、金鑰與網路，內容不含任何真實紀錄，
示範音檔是無聲的。影片沒有聲音，說明寫在畫面下方的字幕列；等待時間比實際短，字幕有註明。
產出：docs/images/*.png、demo.mp4、demo.gif。需要 Chrome、websocket-client，以及 build_av.py 下載的 FFmpeg。
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_av  # noqa: E402
import ui_selftest as st  # noqa: E402

import uvicorn  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402

from app import llm_models  # noqa: E402

OUT = st.PROJECT / "docs" / "images"
W, H, CAP = 1280, 720, 80  # 介面寬高、字幕列高度
Seg = st.Segment


def script(*parts: tuple[float, str]) -> tuple:
    """(每句秒數, 文字) → 分段。"""
    out, t = [], 0.4
    for sec, text in parts:
        out.append(Seg(round(t, 2), round(t + sec, 2), text))
        t += sec + 0.3
    return tuple(out)


def fields(**kw) -> dict:
    return {k: {"text": kw.get(k, ("", ""))[0], "quote": kw.get(k, ("", ""))[1]} for k in ("observed", "cause", "action", "outcome")}


# 最後一筆是影片裡拖進去的那筆：故意沒講原因，用來示範「沒講到不會自己補」
DEMOS = [
    (script((3, "二號車床早上開機的時候，"), (3, "主軸有一點異音，"), (4, "我查是潤滑油的油位太低，"), (3, "補油之後跑十分鐘，"), (2, "聲音就正常了。")),
     fields(observed=("主軸開機時有異音", "主軸有一點異音"), cause=("潤滑油油位太低", "我查是潤滑油的油位太低"),
            action=("補充潤滑油，試跑十分鐘", "補油之後跑十分鐘"), outcome=("聲音恢復正常", "聲音就正常了")), "08:12"),
    (script((3, "這批鋁件的表面有刀紋，"), (4, "我看刀片磨耗已經很明顯，"), (3, "就換一組新的刀片，"), (3, "再切一件表面就好了。")),
     fields(observed=("鋁件表面有刀紋", "這批鋁件的表面有刀紋"), cause=("刀片磨耗明顯", "我看刀片磨耗已經很明顯"),
            action=("更換新刀片", "就換一組新的刀片"), outcome=("再切一件，表面正常", "再切一件表面就好了")), "10:35"),
    (script((3, "三號機銑到一半，"), (3, "聲音突然變得很尖，"), (4, "停下來看刀尖崩了一小角，"), (1.2, "我把刀換掉，"),
            (2, "進給從三百降到兩百四，"), (3, "重新對刀再試切一件，"), (3, "聲音正常，尺寸也在公差內。")),
     fields(observed=("銑削中聲音變尖，刀尖崩一小角", "聲音突然變得很尖，停下來看刀尖崩了一小角"),
            action=("換刀，進給由 300 降到 240", "我把刀換掉，進給從三百降到兩百四"),
            outcome=("試切一件，聲音正常、尺寸在公差內", "再試切一件，聲音正常，尺寸也在公差內")), None),
]


class DemoASR:
    name = "local:small"

    def __init__(self) -> None:
        self.jobs, self.delay = list(DEMOS), 0.0

    def transcribe(self, path, glossary):
        return self.transcribe_timed(path, glossary)[0]

    def transcribe_timed(self, path, glossary):
        time.sleep(self.delay)
        segs = self.jobs.pop(0)[0]
        return "".join(s.text for s in segs), segs


class DemoLLM:
    name = "示範資料"

    def __init__(self) -> None:
        self.jobs, self.delay = list(DEMOS), 0.0

    def complete(self, prompt, timeout):
        time.sleep(self.delay)
        return json.dumps(self.jobs.pop(0)[1], ensure_ascii=False)


STAGE = f"""<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/ui/assets/theme.css"><style>
html,body{{margin:0;background:#1c2430;overflow:hidden;font-family:"Microsoft JhengHei",sans-serif}}
iframe{{border:0;width:{W}px;height:{H}px;display:block;background:#fff}}
#cap{{height:{CAP}px;display:flex;align-items:center;justify-content:center;color:#fff;font-size:26px;letter-spacing:.5px;text-align:center}}
#cap small{{font-size:17px;color:#b9c3cf;margin-left:14px}}
#cur{{position:absolute;left:640px;top:400px;width:26px;height:26px;transition:left .8s ease,top .8s ease;z-index:9;pointer-events:none;opacity:0}}
#cur svg{{filter:drop-shadow(0 1px 2px #0007)}}
#ring{{position:absolute;width:40px;height:40px;margin:-20px;border-radius:50%;border:3px solid #e5484d;opacity:0;z-index:8;pointer-events:none}}
#ring.on{{animation:r .5s ease-out}} @keyframes r{{0%{{opacity:1;transform:scale(.4)}}100%{{opacity:0;transform:scale(1.4)}}}}
#chip{{position:absolute;left:22px;top:18px;background:#fff;border:1px solid #999;border-radius:6px;padding:6px 12px;font-size:15px;white-space:nowrap;display:none;box-shadow:0 3px 10px #0004}}
#card{{position:absolute;left:0;top:0;width:{W}px;height:{H}px;background:#fff;z-index:20;display:flex;flex-direction:column;align-items:center;justify-content:center;transition:opacity .5s}}
#card img{{height:64px;margin-bottom:34px}} #card b{{font-size:76px;color:var(--ink);letter-spacing:10px;margin-right:-10px}}
#card span{{font-size:29px;color:var(--muted);margin-top:22px}}
</style><iframe id="f" src="/ui/index.html"></iframe><div id="cap"></div>
<div id="cur"><svg viewBox="0 0 24 24" width="30"><path d="M4 2l15 11-7 1-4 7z" fill="#111" stroke="#fff" stroke-width="1.6"/></svg><div id="chip">🎙 三號機_換刀.webm</div></div>
<div id="ring"></div><div id="card"><img src="/v1/branding/logo"><b id="ct"></b><span id="cs"></span></div>
<script>
const $=i=>document.getElementById(i), f=$("f"), doc=()=>f.contentDocument, sleep=ms=>new Promise(r=>setTimeout(r,ms));
let pos=[640,400];
const cap=(t,s)=>{{$("cap").innerHTML=t+(s?`<small>${{s}}</small>`:"")}};
const card=(t,s)=>{{$("ct").textContent=t||"";$("cs").textContent=s||"";$("card").style.opacity=t?1:0;$("card").style.pointerEvents="none"}};
async function move(sel){{const e=doc().querySelector(sel);e.scrollIntoView({{block:"nearest"}});await sleep(150);const r=e.getBoundingClientRect();
  pos=[r.left+r.width/2,r.top+r.height/2];$("cur").style.opacity=1;$("cur").style.left=pos[0]+"px";$("cur").style.top=pos[1]+"px";await sleep(950)}}
async function tap(sel){{await move(sel);const g=$("ring");g.style.left=pos[0]+"px";g.style.top=pos[1]+"px";g.classList.remove("on");void g.offsetWidth;g.classList.add("on");
  await sleep(180);doc().querySelector(sel).click();await sleep(350)}}
async function type(sel,text){{const e=doc().querySelector(sel);e.focus();e.value="";for(const c of text){{e.value+=c;await sleep(90)}}}}
async function dropFile(b64){{$("chip").style.display="block";await sleep(500);await move("#drop");doc().querySelector("#drop").classList.add("over");await sleep(700);
  const w=f.contentWindow,d=new w.DataTransfer(),b=Uint8Array.from(atob(b64),c=>c.charCodeAt(0));d.items.add(new w.File([b],"三號機_換刀.webm",{{type:"audio/webm"}}));
  doc().querySelector("#drop").dispatchEvent(new w.DragEvent("drop",{{dataTransfer:d,bubbles:true,cancelable:true}}));$("chip").style.display="none"}}
</script>"""


def ffmpeg_exe() -> Path:
    found = next(iter(build_av.BUILD_ROOT.glob("work-av/ffmpeg-*/bin/ffmpeg.exe")), None)
    if not found:
        sys.exit("找不到 FFmpeg，先跑 python scripts/build_av.py --force")
    return found


class Recorder(threading.Thread):
    """另開一條連線連續截圖；每張記下時間，合成影片時用實際間隔，不假設固定張數。"""

    def __init__(self, ws_url: str, folder: Path) -> None:
        super().__init__(daemon=True)
        self.cdp, self.folder, self.frames, self.stop = st.CDP(ws_url), folder, [], threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            t = time.perf_counter()
            data = self.cdp.call("Page.captureScreenshot", format="jpeg", quality=92)["data"]
            p = self.folder / f"{len(self.frames):05d}.jpg"
            p.write_bytes(base64.b64decode(data))
            self.frames.append((t, p))

    def save(self, mp4: Path, gif: Path) -> None:
        self.stop.set()
        self.join(10)
        lst = self.folder / "list.txt"
        rows = ["ffconcat version 1.0"]
        for (t, p), (t2, _) in zip(self.frames, self.frames[1:] + [(self.frames[-1][0] + 0.5, None)]):
            rows += [f"file '{p.name}'", f"duration {t2 - t:.4f}"]
        lst.write_text("\n".join(rows + [f"file '{self.frames[-1][1].name}'"]), encoding="utf-8")
        ff = ffmpeg_exe()
        base = [ff, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst]
        subprocess.run([*base, "-vf", "fps=15,format=yuv420p", "-c:v", "libopenh264", "-b:v", "1400k", "-movflags", "+faststart", mp4], check=True)
        subprocess.run([*base, "-vf", "fps=5,scale=800:-2:flags=lanczos,split[a][b];[a]palettegen=max_colors=64[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
                        gif], check=True)
        secs = self.frames[-1][0] - self.frames[0][0]
        print(f"✓ 影片 {secs:.0f} 秒、實際每秒 {len(self.frames) / secs:.1f} 張；mp4 {mp4.stat().st_size / 2**20:.1f} MB、gif {gif.stat().st_size / 2**20:.1f} MB")


def take_video(cdp: st.CDP, ws_url: str, base: str, audio_b64: str, asr: DemoASR, llm: DemoLLM, tmp: Path) -> None:
    cdp.call("Emulation.setDeviceMetricsOverride", width=W, height=H + CAP, deviceScaleFactor=1, mobile=False)
    cdp.goto(base + "/stage")
    cdp.wait("doc() && doc().querySelectorAll('#records li[data-id]').length === 2")
    (tmp / "frames").mkdir()
    cdp.js("card('傳下去', '師傅講一遍，經驗傳下去'); cap('')")
    time.sleep(0.6)
    rec = Recorder(ws_url, tmp / "frames")
    rec.start()

    def do(js: str, hold: float = 0.0) -> None:
        cdp.js(f"(async () => {{ {js} }})()")
        time.sleep(hold)

    asr.delay, llm.delay = 3.2, 3.0
    time.sleep(3)
    do("card(); cap('師傅講完，把錄音檔拖進來；也可以按「錄音」直接講')", 2.2)
    do(f"await dropFile('{audio_b64}')", 0.3)
    do("cap('錄音在這台電腦上轉成逐字稿，不會送出去', '（示範影片縮短了等待時間）'); $('cur').style.opacity = 0", 3.2)
    do("cap('接著整理成四欄：看到什麼、判斷原因、怎麼處理、結果', '（示範影片縮短了等待時間）')")
    if not cdp.wait("doc().querySelectorAll('[data-play]').length === 3", 25):
        sys.exit("示範紀錄沒有整理完成")
    do("cap('整理好了。每一欄下面都附上師傅的原話')", 4.2)
    do("cap('按「▶ 聽原句」，直接跳到師傅講那句話的地方'); await tap('[data-play=action]')", 3.8)
    do("cap('師傅沒講到的，不會自己編，會標示「未提及」'); await move('.field.missing')", 3.2)
    do("cap('需要的話，可以按「補上」自己填'); await tap('[data-edit=cause]'); await type('#edit-box', '工件有硬點，進給偏快')", 0.7)
    do("await tap('[data-save=cause]')", 0.4)
    do("cap('人工補的會標出來，日後分得清楚哪些是師傅講的')", 3.6)
    do("cap('可以匯出、列印成 PDF；多筆可以匯成 Excel 能開的表格'); await move('[data-export=md]'); await move('[data-print]');"
       " for (const c of [...doc().querySelectorAll('[data-check]')].slice(0, 2)) await tap(`[data-check=\"${c.dataset.check}\"]`); await move('#export-csv')", 1.4)
    do("cap('整理可以用公司裡自己的模型'); await tap('#open-settings')", 0.2)
    if not cdp.wait("doc().location.pathname.includes('settings') && doc().querySelector('input[name=llm]:checked')"):
        sys.exit("設定頁沒有開啟")
    do("await tap('input[name=llm][value=openai]'); cap('選地端服務時，錄音和逐字稿都不離開工廠')", 4.2)
    do("$('cur').style.opacity = 0; cap(''); card('傳下去', 'PassItDown　開源・可離線使用')", 3)
    rec.save(OUT / "demo.mp4", OUT / "demo.gif")


def take_shots(cdp: st.CDP, base: str, rid: str) -> None:
    def shot(name: str) -> None:
        time.sleep(0.4)
        (OUT / f"{name}.png").write_bytes(base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        print("  ", name)

    def size(h: int) -> None:
        cdp.call("Emulation.setDeviceMetricsOverride", width=W, height=h, deviceScaleFactor=1.5, mobile=False)

    size(H)
    cdp.goto("about:blank")
    cdp.goto(f"{base}/ui/index.html#{rid}")
    cdp.wait("document.querySelectorAll('[data-play]').length >= 3")
    shot("main")
    cdp.js("document.querySelector('[data-edit=cause]').click()")
    cdp.wait("document.getElementById('edit-box')")
    cdp.js("document.getElementById('edit-box').value = '工件有硬點，進給偏快'; document.getElementById('edit-box').scrollIntoView({block: 'center'})")
    shot("edit")
    cdp.goto(base + "/ui/settings.html?wizard=1")
    cdp.wait("document.getElementById('models').rows.length > 0 && document.querySelector('input[name=llm]:checked')")
    cdp.js("document.querySelector('input[name=llm][value=none]').click()")
    shot("wizard")
    cdp.goto("about:blank")
    cdp.goto(base + "/ui/settings.html")
    cdp.wait("document.getElementById('models').rows.length > 0 && document.querySelector('input[name=llm]:checked')")
    cdp.js("""document.querySelector('input[name=llm][value=openai]').click();
        document.getElementById('openai-model').value = 'gemma4:e4b';
        document.getElementById('storage-dir').value = 'D:\\\\傳下去';
        document.getElementById('watch-dir').value = 'D:\\\\錄音收件匣'; document.getElementById('port').value = 8700""")
    for pane in ("llm", "asr", "template", "storage"):
        cdp.js(f"document.querySelector('#set-nav [data-pane=sec-{pane}]').click()")
        if pane == "template":
            cdp.js("document.getElementById('tpl-new').click()")
            cdp.js("document.getElementById('tpl-name').value = '設備巡檢'; document.getElementById('tpl-context').value = '每日設備巡檢紀錄';"
                   "document.getElementById('tpl-glossary').value = '空壓機、油位、皮帶';"
                   "document.getElementById('tpl-fields').innerHTML = [['equipment','設備','巡檢的是哪一台設備'],['finding','發現','看到或聽到的異狀'],"
                   "['next','待辦','還需要誰處理什麼']].map(([key, label, hint]) => fieldRow({key, label, hint})).join('')")
        shot(f"settings-{pane}")


def main() -> int:
    parser = argparse.ArgumentParser(description="產生說明文件的截圖與示範影片")
    parser.add_argument("--shots-only", action="store_true", help="只重做截圖")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="make_media_"))
    silent = tmp / "silent.webm"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "30", "-c:a", "libopus", "-b:a", "16k", silent], check=True)
    port, cdp_port = st.free_port(), st.free_port()
    base = f"http://127.0.0.1:{port}"
    asr, llm = DemoASR(), DemoLLM()
    store = st.SettingsStore(app_dir=tmp / "設定", secrets=st.MemSecrets())
    settings = store.load()
    settings.storage_dir, settings.llm = str(tmp / "紀錄"), {"type": "openai", "base_url": "http://localhost:11434/v1", "model": "gemma4:e4b"}
    store.save(settings)
    service = st.Service(store, config_hook=lambda c: dataclasses.replace(c, asr=asr, llm=llm),
                         models=st.ModelManager(checker=lambda n: n == "small", downloader=lambda n: None))
    service.helper._asr_state = "已載入"  # 示範後端沒有載入步驟，狀態列照已就緒顯示
    today = time.strftime("%Y-%m-%d")
    for _, _, clock in DEMOS[:2]:
        record, future = service.submit(silent)
        future.result(20)
        time.sleep(0.3)
        p = service.records.base / record["id"] / "record.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["created_at"] = f"{today}T{clock}:00"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    llm_models.list_models = lambda base_url, api_key=None: ["gemma4:e4b"]  # 示範環境沒有真的模型服務
    app = st.create_app(service, port)
    app.get("/stage", response_class=HTMLResponse)(lambda: STAGE)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    chrome = subprocess.Popen([st.CHROME, "--headless=new", "--hide-scrollbars", f"--remote-debugging-port={cdp_port}", "--remote-allow-origins=*",
                               f"--user-data-dir={tmp / 'chrome'}", "--no-first-run", "--lang=zh-TW", "--use-fake-ui-for-media-stream",
                               "--autoplay-policy=no-user-gesture-required", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ws_url = None
        for _ in range(100):
            try:
                with st.urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json", timeout=1) as r:
                    ws_url = next((t["webSocketDebuggerUrl"] for t in json.loads(r.read()) if t.get("type") == "page"), None)
                if ws_url:
                    break
            except OSError:
                time.sleep(0.1)
        cdp = st.CDP(ws_url)
        cdp.call("Page.enable")
        if args.shots_only:
            record, future = service.submit(silent)
            future.result(20)
            time.sleep(0.3)
            rid = record["id"]
        else:
            take_video(cdp, ws_url, base, base64.b64encode(silent.read_bytes()).decode(), asr, llm, tmp)
            rid = service.records.list(limit=1)[0]["id"]
            p = service.records.base / rid / "record.json"  # 截圖要示範「補上」，清掉影片裡補的那欄
            data = json.loads(p.read_text(encoding="utf-8"))
            data["edits"] = {}
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        take_shots(cdp, base, rid)
    finally:
        chrome.terminate()
        server.should_exit = True
        service.close()
        time.sleep(0.5)
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
