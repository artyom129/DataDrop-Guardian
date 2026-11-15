from __future__ import annotations

import asyncio
import csv
import io
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import views
from .config import Settings, load_settings
from .database import STATUSES, connect, get_file, init_db, list_files, stats, top_error_fields
from .engine import Engine
from .exporter import csv_bytes, xlsx_bytes
from .monitor import FolderMonitor

log = logging.getLogger(__name__)
BASE = Path(__file__).resolve().parent

Status = Literal["accepted", "quarantined", "duplicate", "error"]
DemoKind = Literal["valid", "invalid", "duplicate"]

HEADER = ["customer_id", "name", "email", "balance", "signup_date"]
DEMO_ROWS = {
    "valid": [
        ["101", "Anna Stone", "anna@example.com", "125.50", "2026-08-01"],
        ["102", "Mark Green", "mark@example.com", "0", "2026-08-02"],
        ["103", "Dana Ray", "dana@example.com", "48.10", "2026-08-02"],
    ],
    "invalid": [
        ["201", "", "broken-email", "-25", "2026/08/01"],
        ["202", "Lena Fox", "lena@example.com", "40", "2026-08-02"],
        ["202", "Lena Fox", "lena.fox@example.com", "45", "2026-08-03"],
        ["203", "Ivan Bell", "ivan@example.com", "nan", "2026-08-04"],
    ],
    "duplicate": [["301", "Same File", "same@example.com", "20", "2026-08-01"]],
}


def demo_csv(kind: str) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows(DEMO_ROWS[kind])
    return out.getvalue().encode("utf-8")


def create_app(config_path=None, settings_override: Settings | None = None) -> FastAPI:
    settings = settings_override or load_settings(config_path)
    init_db(settings.database_path)
    engine = Engine(settings)
    monitor = FolderMonitor(engine)
    max_bytes = settings.max_upload_mb * 1024 * 1024

    @asynccontextmanager
    async def lifespan(app):
        stop = asyncio.Event()

        async def watch():
            while not stop.is_set():
                try:
                    await asyncio.to_thread(monitor.tick)
                except Exception:
                    log.exception("Folder scan failed")
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=settings.scan_interval_seconds)

        task = asyncio.create_task(watch())
        yield
        stop.set()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    app = FastAPI(title=settings.app_name, version="1.1.0", lifespan=lifespan)
    templates = Jinja2Templates(directory=BASE / "templates")
    templates.env.filters["when"] = views.when
    app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

    def page(request: Request, name: str, status_code: int = 200, **context):
        return templates.TemplateResponse(
            request=request,
            name=name,
            context={"app_name": settings.app_name, "monitor": monitor.status, **context},
            status_code=status_code,
        )

    @app.exception_handler(StarletteHTTPException)
    async def errors(request: Request, error: StarletteHTTPException):
        if error.status_code == 404 and not request.url.path.startswith(("/api/", "/exports/", "/health", "/docs", "/openapi")):
            return page(request, "not_found.html", status_code=404)
        return JSONResponse({"detail": error.detail}, status_code=error.status_code)

    def require_file(file_id: int) -> dict:
        item = get_file(settings.database_path, file_id)
        if not item:
            raise HTTPException(404, "File not found")
        return item

    async def read_upload(file: UploadFile) -> tuple[str, bytes]:
        content = await file.read(max_bytes + 1)
        if len(content) > max_bytes:
            raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB")
        if not content:
            raise HTTPException(400, "The file is empty")
        return Path(file.filename or "upload.bin").name, content

    def run_demo(kind: str) -> dict:
        if kind == "duplicate":
            # Accept one copy (or find it already accepted), then send the very same bytes again.
            engine.process(engine.stage("customer_duplicate_source.csv", demo_csv("duplicate")))
            return engine.process(engine.stage("customer_duplicate_again.csv", demo_csv("duplicate")))
        return engine.process(engine.stage(f"customer_{kind}.csv", demo_csv(kind)))

    # Plain `def` handlers run in a thread pool; they used to be `async def`
    # around blocking file and database work.

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        current = stats(settings.database_path)
        return page(
            request,
            "dashboard.html",
            stats=current,
            flow=views.flow(current),
            rows=list_files(settings.database_path, limit=8),
            fields=top_error_fields(settings.database_path),
            settings=settings,
        )

    @app.get("/files", response_class=HTMLResponse)
    def files_page(request: Request, status: str | None = None, q: str | None = None):
        status = status if status in STATUSES else None
        return page(
            request,
            "files.html",
            rows=list_files(settings.database_path, status=status, query=q or None, limit=500),
            status=status or "",
            q=q or "",
            statuses=STATUSES,
        )

    @app.get("/files/{file_id}", response_class=HTMLResponse)
    def detail(request: Request, file_id: int):
        item = require_file(file_id)
        return page(request, "detail.html", item=item, map=views.row_map(item), by_field=views.errors_by_field(item))

    @app.post("/demo/{kind}")
    def demo(kind: DemoKind):
        result = run_demo(kind)
        return RedirectResponse(f"/files/{result['file_id']}", 303)

    @app.post("/upload")
    async def upload(file: UploadFile = File(...)):
        name, content = await read_upload(file)
        result = await asyncio.to_thread(lambda: engine.process(engine.stage(name, content)))
        return RedirectResponse(f"/files/{result['file_id']}", 303)

    @app.post("/files/{file_id}/retry")
    def retry(file_id: int):
        item = require_file(file_id)
        # A duplicate stays a duplicate no matter how often it is retried.
        if item["status"] not in ("quarantined", "error"):
            raise HTTPException(409, "Only quarantined or failed files can be retried")
        source = Path(item["final_path"] or "")
        if not source.is_file():
            raise HTTPException(404, "The original file is no longer on disk")
        result = engine.process(engine.stage(item["filename"], source.read_bytes()))
        return RedirectResponse(f"/files/{result['file_id']}", 303)

    @app.post("/api/demo/{kind}")
    def api_demo(kind: DemoKind):
        return run_demo(kind)

    @app.post("/api/upload")
    async def api_upload(file: UploadFile = File(...)):
        name, content = await read_upload(file)
        return await asyncio.to_thread(lambda: engine.process(engine.stage(name, content)))

    @app.get("/api/files")
    def api_files(status: Status | None = None, q: str | None = None, limit: int = 200):
        return {
            "items": list_files(settings.database_path, status=status, query=q, limit=min(max(limit, 1), 10000)),
            "stats": stats(settings.database_path),
        }

    @app.get("/api/files/{file_id}")
    def api_file(file_id: int):
        return require_file(file_id)

    @app.get("/api/stats")
    def api_stats():
        return {**stats(settings.database_path), "top_error_fields": top_error_fields(settings.database_path)}

    @app.get("/exports/files.csv")
    def export_csv():
        return Response(
            csv_bytes(list_files(settings.database_path, limit=10000)),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=datadrop_audit.csv"},
        )

    @app.get("/exports/files.xlsx")
    def export_xlsx():
        return Response(
            xlsx_bytes(list_files(settings.database_path, limit=10000)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=datadrop_audit.xlsx"},
        )

    @app.get("/health")
    def health():
        try:
            with connect(settings.database_path) as conn:
                conn.execute("SELECT 1")
            database = "ok"
        except Exception:
            database = "unavailable"
        healthy = database == "ok" and not monitor.status.failed
        return JSONResponse(
            {
                "status": "ok" if healthy else "degraded",
                "database": database,
                "pipelines": len(settings.pipelines),
                "incoming": str(settings.incoming_dir),
                "last_scan_at": monitor.status.last_scan_at,
                "waiting_files": monitor.status.waiting,
                "failed_files": monitor.status.failed,
            },
            status_code=200 if database == "ok" else 503,
        )

    return app


app = create_app()
