"""打包「傳下去」（PassItDown）：建乾淨環境 → 裝套件 → PyInstaller 資料夾模式。可重複執行。

用法：
  python scripts/build.py                 # 第一次會建環境並安裝套件，之後只重新打包
  python scripts/build.py --reinstall     # 套件清單改了：重新安裝
  python scripts/build.py --skip-pyinstaller   # 只建環境與安裝（除錯用）
  python scripts/build.py --installer both     # 打包後再做一般版＋離線版安裝檔（Inno Setup）
  python scripts/build.py --installer-only     # 只重做安裝檔（PyInstaller 產出已在）

環境、暫存與產出都放 %LOCALAPPDATA%\\Waysem\\build，不放專案資料夾：
PyInstaller 會產出上千個小檔，專案若放在外接碟會很慢，也多佔空間。
產出：%LOCALAPPDATA%\\Waysem\\build\\dist\\PassItDown\\PassItDown.exe
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import build_av
import third_party

if sys.stdout:
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT = Path(__file__).resolve().parents[1]
VOICE_CORE = next((p for base in (PROJECT, *PROJECT.parents) for p in (base / "voice-core", base / "Functions" / "voice-core")
                   if (p / "pyproject.toml").is_file()), PROJECT / "voice-core")  # 與 app/__init__.py 同樣的找法
BUILD_ROOT = Path(os.environ["LOCALAPPDATA"]) / "Waysem" / "build"
VENV = BUILD_ROOT / "venv"
PY = VENV / "Scripts" / "python.exe"
DIST = BUILD_ROOT / "dist" / "PassItDown"
BASE_PYTHON = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Python" / "Python313" / "python.exe"


def run(cmd: list[str]) -> None:
    print("＄", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True)


def ensure_env(reinstall: bool) -> None:
    if not PY.is_file():
        if not BASE_PYTHON.is_file():
            sys.exit(f"找不到 Python 3.13：{BASE_PYTHON}（打包環境以它建立）")
        run([BASE_PYTHON, "-m", "venv", VENV])
        reinstall = True
    if reinstall:
        run([PY, "-m", "pip", "install", "--upgrade", "pip", "-q"])
        run([PY, "-m", "pip", "install", "-q", "-r", PROJECT / "scripts" / "build_requirements.txt"])
    else:
        print(f"環境已存在：{VENV}（第三方套件清單改了才需加 --reinstall）")
    install_voice_core()
    # 官方 av 套件附帶 GPL 的 x264／x265，每次都換成自己編的（見 build_av.py）
    run([PY, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall", build_av.ensure()])
    if reinstall:
        run([PY, "-m", "pip", "freeze"])


def install_voice_core() -> None:
    """每次打包都從原始碼重裝 voice-core（很小，只多幾秒）。

    只在 --reinstall 時裝的話，voice-core 改版後忘了加參數，安裝檔就會悄悄帶著舊版核心。
    複製到暫存再裝：直接從原始碼資料夾裝會在那裡留下 build／egg-info。--no-deps：相依已由套件清單釘死。
    """
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "voice-core"
        shutil.copytree(VOICE_CORE, src, ignore=shutil.ignore_patterns("build", "*.egg-info", "__pycache__", "tests"))
        run([PY, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall", src])


def build(console: bool) -> None:
    t = time.time()
    dist_root = BUILD_ROOT / ("dist-console" if console else "dist")
    env = {**os.environ, "WAYSEM_BUILD_CONSOLE": "1" if console else "0"}
    cmd = [PY, "-m", "PyInstaller", PROJECT / "scripts" / "build.spec", "--noconfirm", "--clean",
           "--distpath", dist_root, "--workpath", BUILD_ROOT / ("work-console" if console else "work")]
    print("＄", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, env=env)
    out = dist_root / "PassItDown"
    for name in ("LICENSE", "NOTICE"):
        shutil.copy2(PROJECT / name, out / f"{name}.txt")
    count = third_party.write(out / "THIRD_PARTY_NOTICES.txt", BUILD_ROOT / ("work-console" if console else "work") / "build" / "Analysis-00.toc",
                              VENV / "Lib" / "site-packages", BASE_PYTHON.parent, build_av.WHEELS / "ffmpeg-LICENSE.txt",
                              (build_av.WHEELS / "ffmpeg-config.txt").read_text(encoding="utf-8"))
    print(f"✓ 第三方授權聲明：{count} 個元件")
    files = [p for p in out.rglob("*") if p.is_file()]
    if gpl := [p.name for p in files if any(g in p.name.lower() for g in build_av.GPL_LIBS)]:
        sys.exit(f"打包產出含 GPL 元件，不可散布：{gpl}")
    size = sum(p.stat().st_size for p in files)
    print(f"\n✓ 打包完成（{time.time() - t:.0f} s）：{out / 'PassItDown.exe'}{'（除錯版，有主控台）' if console else ''}")
    print(f"  檔案 {len(files)} 個，共 {size / 2**20:.0f} MB")


APP_VERSION = "0.1.1"
INSTALLER_OUT = BUILD_ROOT / "installer"
ISCC_CANDIDATES = [Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Inno Setup 6" / "ISCC.exe",
                   Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"), Path(r"C:\Program Files\Inno Setup 6\ISCC.exe")]


def small_model_dir() -> Path:
    """本機 Hugging Face 快取裡的 small 模型資料夾（交給 faster-whisper 查，不寫死路徑）。"""
    from faster_whisper.utils import download_model
    return Path(download_model("small", local_files_only=True))


def build_installers(which: str) -> None:
    iscc = next((p for p in ISCC_CANDIDATES if p.is_file()), None)
    if iscc is None:
        sys.exit("找不到 Inno Setup 編譯器 ISCC.exe（winget install JRSoftware.InnoSetup）")
    if not (DIST / "PassItDown.exe").is_file():
        sys.exit(f"找不到打包產出：{DIST}（先不加 --installer-only 跑一次）")
    INSTALLER_OUT.mkdir(parents=True, exist_ok=True)
    base = [iscc, "/Qp", f"/DSourceDir={DIST}", f"/DOutputDir={INSTALLER_OUT}", f"/DAppVersion={APP_VERSION}"]
    variants = {"general": [], "offline": ["/DOffline", f"/DModelDir={small_model_dir()}"]}
    for name in (["general", "offline"] if which == "both" else [which]):
        run(base + variants[name] + [PROJECT / "scripts" / "installer.iss"])
    for f in sorted(INSTALLER_OUT.glob(f"PassItDown-{APP_VERSION}*-setup.exe")):
        print(f"✓ 安裝檔：{f}（{f.stat().st_size / 2**20:.0f} MB）")


def main() -> int:
    parser = argparse.ArgumentParser(description="打包「傳下去」PassItDown（PyInstaller 資料夾模式）")
    parser.add_argument("--installer", choices=["general", "offline", "both"],
                        help="打包後再用 Inno Setup 做安裝檔（offline＝附 small 模型）")
    parser.add_argument("--installer-only", action="store_true", help="跳過環境與 PyInstaller，只做安裝檔")
    parser.add_argument("--reinstall", action="store_true", help="重新安裝打包環境的套件")
    parser.add_argument("--skip-pyinstaller", action="store_true", help="只建環境與安裝套件")
    parser.add_argument("--console", action="store_true", help="除錯版：有主控台、輸出到 dist-console（啟動錯誤看得到）")
    args = parser.parse_args()
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    if not args.installer_only:
        ensure_env(args.reinstall)
        if not args.skip_pyinstaller:
            build(args.console)
    if args.installer or args.installer_only:
        build_installers(args.installer or "both")
    return 0


if __name__ == "__main__":
    sys.exit(main())
