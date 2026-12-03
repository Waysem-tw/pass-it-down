"""準備一次發布要上傳的檔案：安裝檔、LGPL 元件的原始碼、SHA-256 清單。

  python scripts/release_files.py        # 先跑過 build.py --installer both

LGPL 元件（FFmpeg、pystray）要隨安裝檔提供對應版本的原始碼。FFmpeg 用的是 BtbN 的編譯版，每日版本之後會被刪，
只放連結不可靠，所以連同編譯腳本（內含各元件的來源與版本）一起打包。
產出：%LOCALAPPDATA%\\Waysem\\build\\release
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

import build
import build_av

OUT = build.BUILD_ROOT / "release"
BTBN_TAG = build_av.FFMPEG_URL.split("/")[-2]
PYSTRAY = "0.19.5"
FETCH = {
    "ffmpeg-n8.1.4-source.tar.gz": "https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/refs/tags/n8.1.4",
    f"FFmpeg-Builds-{BTBN_TAG}-scripts.tar.gz": f"https://codeload.github.com/BtbN/FFmpeg-Builds/tar.gz/refs/tags/{BTBN_TAG}",
    f"pystray-{PYSTRAY}-source.tar.gz": f"https://codeload.github.com/moses-palmer/pystray/tar.gz/refs/tags/v{PYSTRAY}",
}
README = f"""「傳下去」安裝檔內 LGPL 元件的原始碼與編譯資料

- ffmpeg-n8.1.4-source.tar.gz：FFmpeg n8.1.4 原始碼
- FFmpeg-Builds-{BTBN_TAG}-scripts.tar.gz：編譯腳本，內含 FFmpeg 所含各元件的來源網址與版本
- {build_av.FFMPEG_URL.rsplit("/", 1)[-1]}：實際使用的 FFmpeg 編譯版（含標頭檔與函式庫）
- {build_av.AV_URL.rsplit("/", 1)[-1]}：PyAV 原始碼（BSD），用上面的 FFmpeg 重新編譯，步驟見原始碼的 scripts/build_av.py
- pystray-{PYSTRAY}-source.tar.gz：pystray 原始碼

要換成自己編譯的 FFmpeg：編出相同版本系列（avcodec-62 等）的動態函式庫，用 scripts/build_av.py 重編 PyAV 後重新打包，
或以介面相容的檔案取代安裝資料夾 _internal\\av.libs 裡的同名檔案。
"""


def main() -> int:
    installers = [build.INSTALLER_OUT / f"PassItDown-{build.APP_VERSION}{x}-setup.exe" for x in ("", "-offline")]
    for f in installers:
        if not f.is_file():
            sys.exit(f"找不到安裝檔：{f}")
    if installers[1].stat().st_size < 450 * 2**20:
        sys.exit("離線版安裝檔小於 450 MB，可能沒有做完整，請重新執行 build.py --installer-only")
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    sources = [build_av.fetch(build_av.FFMPEG_URL, build_av.FFMPEG_SHA256), build_av.fetch(build_av.AV_URL, build_av.AV_SHA256)]
    for name, url in FETCH.items():
        path = build_av.SOURCES / name
        if not path.is_file():
            print("下載", url, flush=True)
            tmp = path.with_name(name + ".part")
            with urllib.request.urlopen(url, timeout=120) as r, tmp.open("wb") as fh:
                shutil.copyfileobj(r, fh)
            tmp.replace(path)
        sources.append(path)
    with zipfile.ZipFile(OUT / "third-party-sources.zip", "w", zipfile.ZIP_STORED) as z:  # 內容都已壓縮過
        z.writestr("README.txt", "﻿" + README)
        for p in sources:
            z.write(p, p.name)
    for f in installers:
        shutil.copy2(f, OUT / f.name)
    lines = []
    for f in sorted(OUT.iterdir()):
        with f.open("rb") as fh:
            lines.append(f"{hashlib.file_digest(fh, 'sha256').hexdigest()}  {f.name}")
        print(f"✓ {f.name}（{f.stat().st_size / 2**20:.0f} MB）")
    (OUT / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
