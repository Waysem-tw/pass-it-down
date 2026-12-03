"""「傳下去」進入點。啟動後在背景預熱轉錄模型。

  python app/main.py              開視窗＋系統匣
  python app/main.py --hidden     只在系統匣（開機自動啟動用）
  python app/main.py --no-window  只跑本機 API 與監看資料夾、不開視窗也不建系統匣（自動化測試用；錯誤印到主控台）
  --app-dir <資料夾>              改用另一個設定資料夾（測試用；預設 %APPDATA%\\Waysem\\PassItDown）

關視窗＝縮到系統匣，本機 API 與監看資料夾繼續；系統匣選「結束」才完全停止。
只能開一份（具名互斥鎖）；埠號被佔或設定檔壞掉時跳說明，不會無聲消失。
"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 讓 `app` 套件可匯入（直接執行本檔時）
for _stream in (sys.stdout, sys.stderr):  # 中文輸出一律 UTF-8；pythonw（開機自動啟動）沒有主控台，串流是 None
    if _stream is not None:
        _stream.reconfigure(encoding="utf-8")

import uvicorn  # noqa: E402

from app import autostart  # noqa: E402
from app.server import create_app  # noqa: E402
from app.service import Service  # noqa: E402
from app.settings import SettingsStore  # noqa: E402
from app.watcher import Watcher  # noqa: E402

TITLE = "傳下去"  # 產品顯示名；互斥鎖、機碼、資料夾等內部識別碼用 PassItDown（舊版 VoiceHelper 由 app/legacy.py 搬遷）
MUTEX_NAME = "Local\\Waysem.PassItDown"
ERROR_ALREADY_EXISTS = 183


class Notifier:
    def __init__(self, console: bool) -> None:
        self.console = console

    def __call__(self, text: str) -> None:
        if self.console:
            print(f"[{TITLE}] {text}", file=sys.stderr, flush=True)
        else:
            ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x40)


def acquire_single_instance(name: str = MUTEX_NAME):
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        return None
    return handle  # 持有到行程結束


ASFW_ANY = -1


def ask_running_instance_to_show(port: int, timeout: float = 3.0) -> bool:
    """已經有一份在執行時：請它把主畫面帶到最前面。成功回 True；連不上或它沒有視窗回 False。

    Windows 不讓背景程式自己搶前景；使用者剛點捷徑的這份有前景權，先用 AllowSetForegroundWindow 讓出去。
    埠號讀設定檔：若使用者改了埠號但還沒重開，執行中那份仍在舊埠，這裡會連不上 → 退回提示訊息。
    """
    import urllib.error
    import urllib.request

    try:
        ctypes.windll.user32.AllowSetForegroundWindow(ASFW_ANY)
    except (AttributeError, OSError):
        pass
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/app/show", data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


class JsApi:
    """給網頁呼叫的 Python 功能：window.pywebview.api.*

    ⚠ 視窗物件一定要放底線開頭的屬性：pywebview 會把 js_api 的公開屬性逐層展開給網頁，
    公開的 window 會一路鑽進 WinForms 內部無限遞迴（AccessibilityObject.Bounds.Empty…）。
    """

    def __init__(self) -> None:
        self._window = None

    def pick_folder(self, start: str = "") -> str | None:
        import webview
        start_dir = start if start and Path(start).is_dir() else ""
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=start_dir)
        return result[0] if result else None


LOG_MAX_BYTES = 1024 * 1024


def redirect_streams_if_missing(app_dir: Path | None) -> None:
    """沒有主控台（打包版 console=False、pythonw 開機自動啟動）時 sys.stdout／stderr 是 None。

    uvicorn 設定日誌時會呼叫 sys.stdout.isatty()，遇到 None 直接丟例外、伺服器執行緒無聲死掉
    （症狀：exe 起來但 API 連不上，錯誤也無處可印）。導向設定資料夾的 app.log，順便留下可查的日誌。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    from app.settings import default_app_dir

    folder = app_dir or default_app_dir()
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "app.log"
    mode = "w" if log.is_file() and log.stat().st_size > LOG_MAX_BYTES else "a"
    stream = open(log, mode, encoding="utf-8", buffering=1)  # 行緩衝：當掉前的訊息也寫得進去
    stream.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 啟動 =====\n")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def migrate_legacy_data(store: SettingsStore) -> list[str]:
    """舊版名稱（VoiceHelper）的設定資料夾與金鑰搬到新名稱；失敗不擋啟動（見 app/legacy.py）。"""
    from app.legacy import LEGACY_KEYRING_SERVICE, migrate_legacy
    from app.settings import KeyringSecrets

    try:
        return migrate_legacy(store.app_dir, store.secrets, KeyringSecrets(LEGACY_KEYRING_SERVICE))
    except Exception as exc:
        return [f"搬遷失敗：{exc}"]


def exit_after_background(timeout: float = 3.0, exit_fn=os._exit) -> bool:
    """收尾後最多等 timeout 秒讓背景執行緒結束；還有沒結束的就直接結束行程。回傳是否強制結束。

    Python 結束前會等轉錄佇列的工作執行緒（預熱、轉錄）做完，
    按「結束」後程式可能在背景多留數秒到數分鐘、仍佔著單一執行的鎖，這時再開會被當成「已在執行」。
    強制結束只會中斷正在轉錄的那段；錄音副本已在紀錄資料夾，之後可重轉。
    """
    me = threading.current_thread()
    deadline = time.time() + timeout
    for t in threading.enumerate():
        if t is not me and not t.daemon:
            t.join(max(0.0, deadline - time.time()))
    if not any(t is not me and not t.daemon and t.is_alive() for t in threading.enumerate()):
        return False
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    exit_fn(0)
    return True


def start_server(service: Service, port: int, on_show=None) -> uvicorn.Server | None:
    server = uvicorn.Server(uvicorn.Config(create_app(service, port, on_show), host="127.0.0.1", port=port,
                                           log_level="warning"))
    thread = threading.Thread(target=server.run, name="api", daemon=True)
    thread.start()
    deadline = time.time() + 15
    while time.time() < deadline and not server.started and thread.is_alive():
        time.sleep(0.05)
    return server if server.started else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--hidden", action="store_true", help="只在系統匣啟動")
    parser.add_argument("--no-window", action="store_true", help="只跑 API 與監看資料夾（測試用）")
    parser.add_argument("--app-dir", help="設定資料夾（測試用）")
    parser.add_argument("--purge-user-data", action="store_true",
                        help="解除安裝時用：刪除設定與金鑰後結束（不刪錄音紀錄）")
    args = parser.parse_args(argv)
    if args.purge_user_data:  # 要在導向 app.log 之前：否則會先建出記錄檔與資料夾再刪
        from app.purge import purge_user_data

        store = SettingsStore(app_dir=args.app_dir)
        if args.app_dir is None:
            migrate_legacy_data(store)  # 升級後還沒開過新版就解除安裝：舊名稱的資料也一併清掉
        left = purge_user_data(store)
        return 1 if any(not x.endswith("保留資料夾") for x in left) else 0
    notify = Notifier(console=args.no_window)

    store = SettingsStore(app_dir=args.app_dir)
    mutex = acquire_single_instance()
    if mutex is not None and args.app_dir is None:
        # 舊版名稱的資料搬遷：拿到單一執行鎖之後、寫 app.log 之前（先建出新資料夾，舊資料夾就搬不過來）
        legacy_notes = migrate_legacy_data(store)
        try:
            autostart.remove_legacy()  # 是否開機啟動改依搬過來的設定檔重寫（下方 sync_autostart）
        except OSError:
            pass
    else:
        legacy_notes = []
    redirect_streams_if_missing(Path(args.app_dir) if args.app_dir else None)
    for note in legacy_notes:
        print(f"[{TITLE}] 舊版資料搬遷：{note}", flush=True)
    if mutex is None:
        if args.hidden:
            return 0  # 開機自動啟動時已經有一份在跑：安靜結束，不打擾
        try:
            running_port = store.load().port
        except (ValueError, OSError):
            running_port = 8700
        if ask_running_instance_to_show(running_port):
            return 0  # 已把執行中那份的主畫面帶到最前面
        notify("「傳下去」已經在執行中，請從右下角系統匣開啟。")
        return 1

    try:
        service = Service(store)
    except ValueError as error:
        notify(f"設定檔有問題，無法啟動：{error}\n\n刪除這個設定檔後重新開啟，會重新走第一次設定：\n{store.path}")
        return 1

    def sync_autostart(settings) -> None:
        if not args.no_window and autostart.is_enabled() != settings.autostart:
            autostart.set_enabled(settings.autostart)

    service.on_applied.append(sync_autostart)
    try:
        sync_autostart(service.settings)
    except OSError:
        pass

    port = service.settings.port
    show_hook: list = [None]  # 伺服器比視窗早起來；視窗建好後才填入「帶到最前面」的動作

    def on_show() -> bool:
        return bool(show_hook[0] and show_hook[0]())

    server = start_server(service, port, on_show)
    if server is None:
        service.close()
        notify(f"本機埠號 {port} 已被其他程式佔用，無法啟動。\n請到設定檔把 port 改成其他號碼（1024～65535）：\n{store.path}")
        return 1
    service.warm_up_if_ready()  # 背景預熱；第一次設定期間略過，按「完成」才預熱
    watcher = Watcher(service)
    watcher.start()
    url = f"http://127.0.0.1:{port}/"
    print(f"[{TITLE}] 已啟動：{url}", flush=True)

    if args.no_window:
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        watcher.stop()
        service.close()
        server.should_exit = True
        return 0

    import webview

    from app.tray import build_tray

    webview.settings["ALLOW_DOWNLOADS"] = True  # 匯出的 JSON／Markdown／CSV 要能存檔
    from app.display import MINIMUM, PREFERRED, fit_window, logical_work_area

    api = JsApi()
    area = logical_work_area()
    width, height = fit_window(*area) if area else PREFERRED  # 依螢幕可用區域，小筆電不超出螢幕
    window = webview.create_window(TITLE, url, js_api=api, width=width, height=height,
                                   min_size=(min(MINIMUM[0], width), min(MINIMUM[1], height)),
                                   hidden=args.hidden, text_select=True)
    api._window = window
    quitting = threading.Event()

    def on_closing():
        if quitting.is_set():
            return True
        window.hide()  # 關視窗＝縮到系統匣
        return False

    window.events.closing += on_closing

    def show(page: str) -> None:
        window.load_url(f"http://127.0.0.1:{port}{page}")
        window.show()

    def bring_to_front() -> bool:
        """不換頁（保留使用者原本在看的畫面），顯示、還原最小化，暫時置頂再取消讓它跳到最前面。"""
        if quitting.is_set():
            return False
        window.show()
        window.restore()
        window.on_top = True
        window.on_top = False
        return True

    show_hook[0] = bring_to_front

    def toggle_autostart() -> None:
        service.apply_settings(dataclasses.replace(service.settings, autostart=not service.settings.autostart))

    def quit_app() -> None:
        if quitting.is_set():
            return
        quitting.set()
        watcher.stop()
        service.close()
        server.should_exit = True
        tray.stop()
        window.destroy()

    tray = build_tray(open_main=lambda: show("/ui/index.html"), open_settings=lambda: show("/ui/settings.html"),
                      autostart_checked=lambda: service.settings.autostart, toggle_autostart=toggle_autostart,
                      quit_app=quit_app)
    threading.Thread(target=tray.run, name="tray", daemon=True).start()
    webview.start(private_mode=True)  # 阻塞到視窗被 destroy（只有「結束」會走到）
    quit_app()
    exit_after_background()  # 不讓背景的預熱／轉錄把行程與單一執行鎖留住
    return 0


if __name__ == "__main__":
    sys.exit(main())
