"""本機 API。

只綁 127.0.0.1 由 main 啟動 uvicorn 時指定。綁本機擋不住「本機瀏覽器裡的惡意網頁」，所以另外：
  - Host 標頭必須是 127.0.0.1 或 localhost（防 DNS rebinding）
  - 寫入類請求（POST／PUT／PATCH／DELETE）的 Origin 只接受自家介面，或沒有 Origin（程式呼叫）（防跨站請求）
"""

from __future__ import annotations

import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from voice_core import Template, TranscribeError  # noqa: E402  來源見 app/__init__.py

from . import llm_models  # noqa: E402
from .service import RerunRefused, Service  # noqa: E402
from .settings import Settings  # noqa: E402

UI_DIR = Path(__file__).resolve().parent / "ui"
DEFAULT_LOGO = UI_DIR / "assets" / "wordmark_zh.png"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class FieldEdit(BaseModel):
    text: str


class ModelQuery(BaseModel):
    base_url: str
    api_key: str | None = None  # 只用這次帶來的金鑰，不讀已存金鑰


def _host_only(value: str) -> str:
    value = value.strip().lower()
    if value.startswith("["):  # IPv6 字面值
        return value.split("]")[0] + "]"
    return value.rsplit(":", 1)[0] if ":" in value else value


def create_app(service: Service, port: int, on_show: Callable[[], bool] | None = None) -> FastAPI:
    """on_show：把主畫面帶到最前面；回傳 False＝目前沒有視窗（--no-window 或視窗還沒建好）。"""
    app = FastAPI(title="傳下去 本機 API", version="1.0.0")
    allowed_origins = {f"http://{h}:{port}" for h in LOCAL_HOSTS}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if _host_only(request.headers.get("host", "")) not in LOCAL_HOSTS:
            return JSONResponse({"detail": "只接受本機位址（127.0.0.1／localhost）"}, status_code=403)
        origin = request.headers.get("origin")
        if request.method in WRITE_METHODS and origin is not None and origin.rstrip("/") not in allowed_origins:
            return JSONResponse({"detail": "不接受其他網站送來的寫入請求"}, status_code=403)
        return await call_next(request)

    def save_upload(upload: UploadFile) -> Path:
        tmp_dir = Path(tempfile.gettempdir()) / "pass_it_down_uploads"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        path = tmp_dir / f"{uuid.uuid4().hex}{Path(upload.filename or '').suffix.lower()}"
        with path.open("wb") as fh:
            shutil.copyfileobj(upload.file, fh)
        if path.stat().st_size == 0:
            path.unlink(missing_ok=True)
            raise HTTPException(400, "沒有收到錄音內容")
        return path

    def record_or_404(record_id: str) -> dict:
        try:
            return service.records.get(record_id)
        except KeyError as error:
            raise HTTPException(404, str(error).strip("'\"")) from None

    # ---- 介面----

    app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/ui/index.html")

    # 直接開 logo 網址時 SVG 會被當成文件；sandbox 讓它變成獨立來源、指令碼不執行（介面本身只用 <img> 顯示）
    LOGO_HEADERS = {"Cache-Control": "no-cache",
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
                    "X-Content-Type-Options": "nosniff"}

    @app.get("/v1/branding/logo")
    def branding_logo():
        """標頭 logo：有自訂回自訂，否則回微兆預設字標。"""
        custom = service.settings_store.custom_logo()
        if custom is None:
            return FileResponse(DEFAULT_LOGO, headers=LOGO_HEADERS)
        media = "image/svg+xml" if custom.suffix == ".svg" else "image/png"
        return FileResponse(custom, media_type=media, headers=LOGO_HEADERS)

    @app.put("/v1/branding/logo")
    def upload_logo(file: UploadFile = File(...)):
        try:
            service.settings_store.set_logo(file.file.read())
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        return {"custom": True}

    @app.delete("/v1/branding/logo")
    def reset_logo():
        service.settings_store.clear_logo()
        return {"custom": False}

    # ---- 本機轉錄模型----

    @app.get("/v1/models")
    def list_models():
        return service.models.list()

    @app.post("/v1/models/{name}/download", status_code=202)
    def download_model(name: str):
        try:
            return {"name": name, "state": service.download_model(name)}
        except ValueError as error:
            raise HTTPException(400, str(error)) from None

    # ---- 狀態 ----

    @app.post("/v1/app/show")
    def app_show():
        """再開一次程式時，新開的那份呼叫這裡，讓已在執行的這份把主畫面帶到最前面。
        寫入類請求，受 Origin 檢查保護（別的網站叫不動）。"""
        if on_show is None or not on_show():
            raise HTTPException(409, "目前沒有可顯示的視窗")
        return {"shown": True}

    @app.get("/v1/status")
    def status():
        return service.status()

    # ---- OpenAI 相容：只轉錄 ----

    @app.post("/v1/audio/transcriptions")
    def transcriptions(file: UploadFile = File(...), model: str | None = Form(None), language: str | None = Form(None),
                       response_format: str = Form("json")):
        if response_format not in ("json", "text"):
            return JSONResponse({"error": {"message": "response_format 只支援 json 或 text"}}, status_code=400)
        if service.helper is None:
            return JSONResponse({"error": {"message": f"轉錄後端無法啟動：{service.config_error}"}}, status_code=503)
        path = save_upload(file)
        try:
            text = service.helper.transcribe(path).text
        except TranscribeError as error:
            return JSONResponse({"error": {"message": str(error)}}, status_code=500)
        finally:
            path.unlink(missing_ok=True)
        return PlainTextResponse(text) if response_format == "text" else {"text": text}

    # ---- 紀錄 ----

    @app.post("/v1/cases")
    def create_case(file: UploadFile = File(...), template: str | None = Form(None), wait: bool = Query(False),
                    extract: bool | None = Query(None)):
        """extract：不帶＝照設定「錄音進來就自動整理」；true／false＝這一筆指定要不要整理。"""
        if template is not None and template != service.settings.template:
            raise HTTPException(400, f"v1 只用目前選用的模板「{service.settings.template}」；要換模板請改設定")
        path = save_upload(file)
        try:
            record, future = service.submit(path, original_name=file.filename or path.name, is_upload=True,
                                            extract=extract)
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None
        finally:
            path.unlink(missing_ok=True)  # 上傳檔一律已複製進紀錄資料夾
        if wait:
            future.result()
            for _ in range(50):  # 完成回呼寫回紀錄庫是非同步的，最多等 5 秒
                current = service.records.get(record["id"])
                if current["result"]["status"] != "queued":
                    return current
                time.sleep(0.1)
            return service.records.get(record["id"])
        return JSONResponse({"id": record["id"], "status": "queued"}, status_code=202)

    def with_busy(record: dict) -> dict:
        """busy：這筆正在排隊或處理中（畫面據此停用重跑鈕）。紀錄寫著 queued 但 busy 為 false＝上次程式中斷留下的。"""
        return {**record, "busy": service.is_busy(record["id"])}

    @app.get("/v1/cases")
    def list_cases(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
        return [with_busy(r) for r in service.records.list(limit=limit, offset=offset)]

    @app.get("/v1/cases/{record_id}")
    def get_case(record_id: str):
        return with_busy(record_or_404(record_id))

    def rerun(record_id: str, mode: str):
        record_or_404(record_id)
        try:
            return JSONResponse(with_busy(service.rerun(record_id, mode)), status_code=202)
        except RerunRefused as error:
            raise HTTPException(409, str(error)) from None
        except RuntimeError as error:  # 轉錄後端無法啟動、VoiceHelper 已關閉
            raise HTTPException(503, str(error)) from None

    @app.post("/v1/cases/{record_id}/reextract", status_code=202)
    def reextract_case(record_id: str):
        """沿用逐字稿重新整理，覆蓋舊結果、清掉人工修正。沒有逐字稿或正在處理回 409。"""
        return rerun(record_id, "extract")

    @app.post("/v1/cases/{record_id}/retranscribe", status_code=202)
    def retranscribe_case(record_id: str):
        """從錄音副本用目前轉錄模型重轉，轉完照設定決定要不要整理。沒有副本或正在處理回 409。"""
        return rerun(record_id, "transcribe")

    AUDIO_TYPES = {".webm": "audio/webm", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
                   ".ogg": "audio/ogg", ".oga": "audio/ogg", ".flac": "audio/flac"}

    @app.get("/v1/cases/{record_id}/audio")
    def case_audio(record_id: str):
        """回這筆紀錄的錄音副本給播放器（支援 Range，才能跳到原句所在段落）；沒有副本回 404。"""
        record_or_404(record_id)
        path = service.records.audio_copy(record_id)
        if path is None:
            raise HTTPException(404, "這筆紀錄沒有保存錄音副本")
        return FileResponse(path, media_type=AUDIO_TYPES.get(path.suffix.lower(), "application/octet-stream"),
                            headers={"Cache-Control": "no-cache"})

    @app.delete("/v1/cases/{record_id}")
    def delete_case(record_id: str):
        record_or_404(record_id)
        service.records.delete(record_id)
        return {"deleted": record_id}

    @app.patch("/v1/cases/{record_id}/fields/{key}")
    def edit_field(record_id: str, key: str, body: FieldEdit):
        record_or_404(record_id)
        try:
            return service.records.edit_field(record_id, key, body.text)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None

    @app.get("/v1/cases/{record_id}/export")
    def export_case(record_id: str, format: str = Query("json", pattern="^(json|md)$")):
        record_or_404(record_id)
        if format == "md":
            return Response(service.records.export_markdown(record_id), media_type="text/markdown; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{record_id}.md"'})
        return Response(service.records.export_json(record_id), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{record_id}.json"'})

    @app.get("/v1/export.csv")
    def export_csv(ids: str = Query(..., description="逗號分隔的紀錄編號")):
        id_list = [i for i in ids.split(",") if i]
        for i in id_list:
            record_or_404(i)
        return Response(service.records.export_csv(id_list), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="records.csv"'})

    # ---- 模板 ----

    @app.get("/v1/templates")
    def list_templates():
        return [t.to_dict() for t in service.settings_store.list_templates()]

    @app.post("/v1/templates", status_code=201)
    def create_template(body: dict):
        try:
            template = Template.from_dict(body)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        if service.settings_store.get_template(template.name) is not None:
            raise HTTPException(409, f"已有模板「{template.name}」，要修改請用 PUT")
        try:
            service.settings_store.save_template(template)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        return template.to_dict()

    @app.put("/v1/templates/{name}")
    def update_template(name: str, body: dict):
        try:
            template = Template.from_dict({**body, "name": name})
            if service.settings_store.get_template(name) is None:
                raise HTTPException(404, f"找不到模板「{name}」")
            service.settings_store.save_template(template)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        if name == service.settings.template:
            service.apply_settings(service.settings)  # 使用中的模板改了，立即套用
        return template.to_dict()

    @app.delete("/v1/templates/{name}")
    def delete_template(name: str):
        try:
            service.settings_store.delete_template(name, in_use=service.settings.template)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        return {"deleted": name}

    # ---- 地端模型清單（只查地端；判定、轉址、代理、金鑰規則見 llm_models）----

    @app.post("/v1/llm/models")
    def llm_model_list(body: ModelQuery):
        try:
            return {"models": llm_models.list_models(body.base_url, body.api_key)}
        except llm_models.NotLocalError as error:
            raise HTTPException(400, str(error)) from None
        except llm_models.LookupFailed as error:
            raise HTTPException(502, str(error)) from None

    # ---- 設定 ----

    @app.get("/v1/settings")
    def get_settings():
        return service.settings_store.public_view(service.settings)

    @app.put("/v1/settings")
    def put_settings(body: dict):
        try:
            new = Settings.from_dict(body)
            error = service.apply_settings(new)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        return {**service.settings_store.public_view(service.settings), "config_error": error}

    @app.delete("/v1/settings/keys/{slot}")
    def clear_key(slot: str):
        """清除已存金鑰（llm／asr）並立即重新套用。"""
        try:
            error = service.clear_key(slot)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        return {**service.settings_store.public_view(service.settings), "config_error": error}

    return app
