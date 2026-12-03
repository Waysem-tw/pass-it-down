# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包設定（資料夾模式；使用者不需另裝 Python）。由 scripts/build.py 呼叫。
#
# 要特別帶進去、PyInstaller 自己找不到的：
#   app/ui                    介面網頁與品牌資產（server.py 以 Path(__file__).parent / "ui" 找）
#   faster_whisper 資料檔      VAD 用的 silero onnx 模型（不帶就無法 vad_filter）
#   ctranslate2 動態函式庫     轉錄引擎本體的 DLL
#   keyring.backends.Windows  金鑰存 Windows 認證管理員（keyring 用 entry point 動態找後端，靜態分析看不到）
#   uvicorn 子模組             依字串動態載入 loops／protocols／lifespan
#   app.tray                  main.py 在函式內才匯入
# 轉錄模型本身不在這裡：一般版由首次設定精靈下載；附模型的離線版由安裝檔處理。

import os

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

PROJECT = os.path.abspath(os.path.join(SPECPATH, ".."))
APP = os.path.join(PROJECT, "app")

datas = [(os.path.join(APP, "ui"), "app/ui")]
datas += collect_data_files("faster_whisper")
binaries = collect_dynamic_libs("ctranslate2")
hiddenimports = (["keyring.backends.Windows", "app.tray", "pystray._win32"]
                 + collect_submodules("uvicorn"))

a = Analysis(
    [os.path.join(APP, "main.py")],
    pathex=[PROJECT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "pytest", "IPython"],
    noarchive=False,
)
# cudnn64_9.dll 是 NVIDIA 顯示卡加速用的，沒有其他檔案依賴它；本程式只用 CPU，不帶
a.binaries = [b for b in a.binaries if "cudnn" not in b[0].lower()]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PassItDown",
    icon=os.path.join(APP, "ui", "assets", "icon.ico"),
    # 不跳主控台；main.py 已處理沒有 stdout／stderr 的情況。除錯版（build.py --console）才開，啟動錯誤看得到
    console=os.environ.get("WAYSEM_BUILD_CONSOLE") == "1",
)
coll = COLLECT(exe, a.binaries, a.datas, name="PassItDown")
