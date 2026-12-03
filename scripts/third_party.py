"""產生安裝檔的第三方授權聲明 THIRD_PARTY_NOTICES.txt。由 build.py 在打包後呼叫。

不手寫清單：讀 PyInstaller 的打包紀錄，找出真正放進安裝檔的 Python 套件，逐一附上名稱、版本、授權與授權原文。
套件自己沒附授權檔的，原文放 scripts/licenses/<套件名>.txt；兩邊都沒有就停止，不產出缺漏的聲明。
Python 套件以外的元件（FFmpeg、轉錄模型等）列在 EXTRA。
"""

from __future__ import annotations

import ast
import importlib.metadata as md
import re
from pathlib import Path

LICENSES = Path(__file__).resolve().parent / "licenses"
LINE = "=" * 78


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, (list, tuple)):
        for x in obj:
            yield from _strings(x)


def bundled(toc: Path, site: Path) -> list[md.Distribution]:
    """打包紀錄裡有哪些檔案來自 site-packages，回推是哪些套件。"""
    owner: dict[str, md.Distribution] = {}
    for dist in md.distributions(path=[str(site)]):
        for f in dist.files or []:
            owner[str((site / f).resolve()).lower()] = dist
    found, unknown, base = {}, set(), str(site.resolve()).lower()
    for s in _strings(ast.literal_eval(toc.read_text(encoding="utf-8"))):
        path = s.lower().replace("/", "\\")
        if not path.startswith(base):
            continue
        dist = owner.get(str(Path(path)))
        if dist:
            found[_canon(dist.metadata["Name"])] = dist
        elif Path(path).is_file() and "__pycache__" not in path:
            unknown.add(path)
    if unknown:
        raise SystemExit(f"打包紀錄裡有 {len(unknown)} 個檔案找不到屬於哪個套件：{sorted(unknown)[:5]}")
    found.pop("voice-core", None)  # 本專案自己的模組
    return [found[k] for k in sorted(found)]


# 套件中繼資料寫得不完整或與授權原文不符的，照原文寫
SPECIAL = {
    "clr-loader": "MIT",
    "proxy-tools": "BSD-3-Clause",  # 中繼資料寫 MIT，授權檔是 BSD
    "pyinstaller": "GPL-2.0-or-later，附例外條款：用它打包出來的程式可採任何授權（安裝檔內只有啟動程式）",
    "pyinstaller-hooks-contrib": "Apache-2.0（安裝檔內的執行期程式；其餘為 GPL-2.0-or-later，未放入）",
}


def license_name(dist: md.Distribution) -> str:
    m = dist.metadata
    if _canon(m["Name"]) in SPECIAL:
        return SPECIAL[_canon(m["Name"])]
    text = (m.get("License-Expression") or "").strip()
    classifiers = [c.split("::")[-1].strip() for c in m.get_all("Classifier") or [] if c.startswith("License ::")]
    short = (m.get("License") or "").strip()
    return text or "、".join(classifiers) or (short if 0 < len(short) < 80 and "\n" not in short else "") or "見授權原文"


def license_texts(dist: md.Distribution) -> list[str]:
    """套件附的授權、版權與聲明檔；沒有就用 scripts/licenses 的。"""
    files = [f for f in dist.files or [] if re.match(r"(?i)(licen[cs]e|copying|notice|thirdparty|third.?party)", f.name)
             and f.suffix.lower() in {"", ".txt", ".md", ".rst", ".apache", ".bsd", ".lgpl"} and Path(f.locate()).is_file()]
    texts = [f"[{f.name}]\n{Path(f.locate()).read_text(encoding='utf-8', errors='replace').strip()}" for f in files]
    extra = LICENSES / f"{dist.metadata['Name']}.txt"
    if extra.is_file():
        texts.append(extra.read_text(encoding="utf-8").strip())
    return list(dict.fromkeys(texts))


def extras(python_home: Path, ffmpeg_license: Path, ffmpeg_config: str, offline_note: bool = True) -> list[tuple[str, str, str, str]]:
    """（名稱, 授權, 說明, 原文）"""
    def own(name: str) -> str:
        return (LICENSES / name).read_text(encoding="utf-8").strip()

    libs = "、".join(sorted(set(re.findall(r"--enable-(lib\w+)", ffmpeg_config))))
    out = [
        ("Python 3.13", "PSF-2.0", "程式執行環境；原文含 OpenSSL 等隨附元件的授權。https://www.python.org",
         (python_home / "LICENSE.txt").read_text(encoding="utf-8", errors="replace").strip()),
        ("FFmpeg 8.1.4", "LGPL-3.0-or-later",
         "讀取音檔用，以動態函式庫（av.libs 資料夾）提供，可以換成介面相容的自行編譯版本。沒有啟用 GPL 與 nonfree 項目。\n"
         "原始碼：https://ffmpeg.org（版本 n8.1.4）；編譯設定與所含元件的來源：https://github.com/BtbN/FFmpeg-Builds\n"
         f"所含元件：{libs}\nLGPL 第 3 版是 GPL 第 3 版的補充條款，依規定一併附上 GPL 第 3 版原文；FFmpeg 本身適用的是 LGPL。",
         ffmpeg_license.read_text(encoding="utf-8", errors="replace").strip() + "\n\n" + own("GPL-3.0.txt")),
        ("Intel OpenMP Runtime（libiomp5md.dll）", "Intel End User License Agreement for Developer Tools",
         "隨 CTranslate2 附帶。只能隨本程式一起散布；依 Intel 條款，不得對這個檔案反向工程、反編譯或反組譯。", own("intel-openmp.txt")),
        ("Microsoft Edge WebView2 SDK", "BSD-3-Clause", "隨 pywebview 附帶，用來顯示視窗畫面。", own("webview2.txt")),
        ("Silero VAD 模型", "MIT", "隨 faster-whisper 附帶，用來找出有人說話的片段。https://github.com/snakers4/silero-vad", own("silero-vad.txt")),
    ]
    if offline_note:
        out.append(("Whisper small 模型", "MIT", "離線版安裝檔附帶；一般版由使用者下載。OpenAI Whisper，由 SYSTRAN 轉成 faster-whisper 格式。\n"
                    "https://huggingface.co/Systran/faster-whisper-small", own("whisper-model.txt")))
    return out


def write(out: Path, toc: Path, site: Path, python_home: Path, ffmpeg_license: Path, ffmpeg_config: str) -> int:
    dists = bundled(toc, site)
    rows, body, missing = [], [], []
    for d in dists:
        name, version, texts = d.metadata["Name"], d.version, license_texts(d)
        if not texts:
            missing.append(name)
        rows.append(f"  {name} {version} — {license_name(d)}")
        home = d.metadata.get("Home-page") or next((u.split(",", 1)[1].strip() for u in d.metadata.get_all("Project-URL") or []
                                                    if re.match(r"(?i)(home|source|repo|github)", u)), "")
        body.append(f"{LINE}\n{name} {version}\n授權：{license_name(d)}\n{home}\n{LINE}\n\n" + "\n\n".join(texts))
    if missing:
        raise SystemExit(f"這些套件找不到授權原文，請補到 {LICENSES}：{missing}")
    for name, lic, note, text in extras(python_home, ffmpeg_license, ffmpeg_config):
        rows.append(f"  {name} — {lic}")
        body.append(f"{LINE}\n{name}\n授權：{lic}\n{note}\n{LINE}\n\n{text}")
    head = ("「傳下去」（PassItDown）第三方元件授權聲明\n\n"
            "本程式使用下列第三方元件，各自依其授權條款散布；本程式自己的程式碼採 Apache-2.0（見 LICENSE）。\n"
            "各元件的授權原文附在清單之後。\n\n")
    out.write_text(head + "\n".join(rows) + "\n\n\n" + "\n\n\n".join(body) + "\n", encoding="utf-8-sig")
    return len(rows)
