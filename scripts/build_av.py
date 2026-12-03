"""編譯不含 GPL 元件的 PyAV（讀音檔用）。由 build.py 自動呼叫；已編好就直接用。

為什麼要自己編：PyPI 上的 av 套件附帶 x264、x265 兩個 GPL 授權的影片編碼函式庫，而且載入時就需要、不能直接刪。
本程式只讀聲音、用不到。這裡改用 LGPL 版的 FFmpeg（停用 x264、x265）重新編譯同一版 PyAV。

需要：Visual Studio 2019 以上的 C++ 編譯工具、可連網（第一次）。兩個來源檔都核對 SHA-256，不符就停。
產出：%LOCALAPPDATA%\\Waysem\\build\\wheels\\av-*.whl

  python scripts/build_av.py            # 沒有才編
  python scripts/build_av.py --force    # 重編
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

if sys.stdout:
    sys.stdout.reconfigure(encoding="utf-8")

BUILD_ROOT = Path(os.environ["LOCALAPPDATA"]) / "Waysem" / "build"
WHEELS = BUILD_ROOT / "wheels"
SOURCES = BUILD_ROOT / "sources"  # 下載的原檔留著：發布安裝檔時要能提供對應版本
WORK = BUILD_ROOT / "work-av"
VENV = BUILD_ROOT / "venv-av"  # 只給編譯用，不會進安裝檔
PY = VENV / "Scripts" / "python.exe"
BASE_PYTHON = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Python" / "Python313" / "python.exe"

AV_URL = ("https://files.pythonhosted.org/packages/ae/a4/570a5a35c8638aba01e739925846c35fdd6b0756a15526766d0a4dd3b7df/"
          "av-18.0.0.tar.gz")
AV_SHA256 = "4ef7e72c3d3a872584a1215173b16e0226811037f40dcdbf75992631098df1ba"
FFMPEG_URL = ("https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-12-02-15-56/"
              "ffmpeg-n8.1.4-win64-lgpl-shared-8.1.zip")
FFMPEG_SHA256 = "0bb240b7edbdc115c647ae84164180412c0efa47fadffd2ba4ab70119f7d8bbd"
GPL_LIBS = ("x264", "x265", "xvid", "vidstab", "rubberband", "postproc")


def run(cmd: list, **kw) -> None:
    print("＄", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def fetch(url: str, sha256: str) -> Path:
    path = SOURCES / url.rsplit("/", 1)[-1]
    if not path.is_file():
        SOURCES.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        print(f"下載 {url}", flush=True)
        with urllib.request.urlopen(url, timeout=60) as r, tmp.open("wb") as fh:
            shutil.copyfileobj(r, fh)
        os.replace(tmp, path)
    got = hashlib.sha256(path.read_bytes()).hexdigest()
    if got != sha256:
        sys.exit(f"檔案指紋不符，停止：{path}\n  應為 {sha256}\n  實際 {got}")
    return path


def msvc_env() -> dict[str, str]:
    """載入 Visual Studio 的 x64 編譯環境。自己找 vcvars64.bat：setuptools 靠 vswhere 的元件登記，有裝卻沒登記時會找不到。"""
    roots = [Path(os.environ[k]) / "Microsoft Visual Studio" for k in ("ProgramFiles", "ProgramFiles(x86)") if k in os.environ]
    found = sorted(p for r in roots for p in r.glob("20*/*/VC/Auxiliary/Build/vcvars64.bat"))
    if not found:
        sys.exit("找不到 Visual Studio 的 C++ 編譯工具（安裝 Build Tools for Visual Studio，勾選「使用 C++ 的桌面開發」）")
    out = subprocess.run(f'"{found[-1]}" >nul && set', shell=True, capture_output=True, check=True).stdout
    env = dict(line.split("=", 1) for line in out.decode("mbcs", errors="replace").splitlines() if "=" in line)
    if "INCLUDE" not in {k.upper() for k in env}:
        sys.exit(f"編譯環境載入失敗：{found[-1]}")
    return {**env, "DISTUTILS_USE_SDK": "1", "MSSdk": "1"}


def gpl_files(wheel: Path) -> list[str]:
    return [n for n in zipfile.ZipFile(wheel).namelist() if any(g in n.lower() for g in GPL_LIBS)]


def build() -> Path:
    av_src, ff_zip = fetch(AV_URL, AV_SHA256), fetch(FFMPEG_URL, FFMPEG_SHA256)
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    with tarfile.open(av_src) as t:
        t.extractall(WORK, filter="data")
    with zipfile.ZipFile(ff_zip) as z:
        z.extractall(WORK)
    src = next(p for p in WORK.iterdir() if p.name.startswith("av-"))
    ffmpeg = next(p for p in WORK.iterdir() if p.name.startswith("ffmpeg-"))
    # 元件也可能直接編進函式庫裡、看檔名看不出來，所以另查 FFmpeg 自己記錄的編譯設定
    config = subprocess.run([str(ffmpeg / "bin" / "ffmpeg.exe"), "-hide_banner", "-version"], capture_output=True, check=True,
                            text=True, encoding="utf-8").stdout
    enabled = [w for w in config.split() if w in {"--enable-gpl", "--enable-nonfree", *(f"--enable-lib{g}" for g in GPL_LIBS)}]
    if enabled or "configuration:" not in config:
        sys.exit(f"這份 FFmpeg 啟用了 GPL 或 nonfree 項目，停止：{enabled or '讀不到編譯設定'}")
    if not PY.is_file():
        run([BASE_PYTHON, "-m", "venv", VENV])
        run([PY, "-m", "pip", "install", "-q", "setuptools==84.2.1", "cython>=3.1,<4", "wheel", "delvewheel"])
    run([PY, "setup.py", "bdist_wheel", "--dist-dir", WORK / "raw", f"--ffmpeg-dir={ffmpeg}"],
        cwd=src, env=msvc_env())
    raw = next((WORK / "raw").glob("av-*.whl"))
    # 把用到的 FFmpeg 函式庫一起放進套件（與官方套件相同的做法）
    run([PY, "-m", "delvewheel", "repair", "--add-path", ffmpeg / "bin", "-w", WORK / "fixed", raw])
    fixed = next((WORK / "fixed").glob("av-*.whl"))
    if bad := gpl_files(fixed):
        sys.exit(f"編出來的套件仍含 GPL 元件，停止：{bad}")
    WHEELS.mkdir(parents=True, exist_ok=True)
    out = WHEELS / fixed.name
    shutil.copy2(fixed, out)
    shutil.copy2(ffmpeg / "LICENSE.txt", WHEELS / "ffmpeg-LICENSE.txt")
    (WHEELS / "ffmpeg-config.txt").write_text(config, encoding="utf-8")
    print(f"✓ {out}（{out.stat().st_size / 2**20:.0f} MB）")
    return out


def ensure(force: bool = False) -> Path:
    found = next(iter(WHEELS.glob("av-18.0.0-*.whl")), None) if WHEELS.is_dir() else None
    return found if found and not force else build()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="編譯不含 GPL 元件的 PyAV")
    parser.add_argument("--force", action="store_true", help="已經編好也重編")
    ensure(parser.parse_args().force)
