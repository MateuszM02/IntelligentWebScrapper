"""Local web server: JSON API plus the single-page UI. Binds to 127.0.0.1 only."""
from __future__ import annotations

import importlib.util
import inspect
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from . import __version__, config, llm
from .collect import MAX_RECORDS
from .config import _validate_text, uploads_dir
from .db import Database
from .errors import UserError
from .export import EXPORTERS, filter_and_order
from .pipeline import Pipeline, ScrapeOptions
from .sources import SUPPORTED_EXT, resolve_source

STATIC_DIR = Path(__file__).parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
UPLOAD_KEEP_SECONDS = 7 * 24 * 3600


class JobRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2000)      # web address, file path or folder
    fields: list[str] | None = None
    exclude: list[str] = []
    field_match: Literal["llm", "exact"] = "llm"     # llm: by meaning (an LLM call); exact: no LLM call
    login_mode: Literal["window", "fail"] = "window"
    max_records: int = Field(ge=1, le=MAX_RECORDS)             # required: the main limit
    max_pages: int | None = Field(default=None, ge=1, le=1000)  # optional: whichever comes first
    respect_robots: bool = True
    force_browser: bool = False
    regenerate_schema: bool = False

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        cleaned, err = _validate_text("url", value, max_len=2000)
        if err:
            raise ValueError(err)
        return cleaned

    @field_validator("fields", "exclude")
    @classmethod
    def _check_field_list(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) > 50:
            raise ValueError("field list may contain at most 50 entries")
        out: list[str] = []
        for item in value:
            cleaned, err = _validate_text("field name", item, max_len=100)
            if err:
                raise ValueError(err)
            out.append(cleaned)
        return out


class PreviewRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    respect_robots: bool = True
    force_browser: bool = False

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        cleaned, err = _validate_text("url", value, max_len=2000)
        if err:
            raise ValueError(err)
        return cleaned


def _hostname(value: str) -> str:
    """'localhost:8765' -> 'localhost'; '[::1]:8765' -> '[::1]'."""
    v = value.strip().lower()
    if v.startswith("["):
        return v.split("]")[0] + "]"
    return v.split(":")[0]


def _cleanup_uploads() -> None:
    cutoff = time.time() - UPLOAD_KEEP_SECONDS
    for folder in uploads_dir().iterdir():
        try:
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass


_STATUS_LOCK = threading.Lock()
_llm_cache: dict[str, Any] = {"at": 0.0, "value": None}
_browser_cache: dict[str, Any] = {"at": 0.0, "value": None}


def invalidate_llm_status_cache() -> None:
    """Force the next /api/health call to re-check LLM readiness (called after settings updates)."""
    with _STATUS_LOCK:
        _llm_cache.update(at=0.0, value=None)


def _llm_status_cached() -> tuple[bool, str]:
    with _STATUS_LOCK:
        if _llm_cache["value"] is not None and time.time() - _llm_cache["at"] <= 60:
            return _llm_cache["value"]
    value = llm.status()
    with _STATUS_LOCK:
        _llm_cache.update(at=time.time(), value=value)
    return value


def _browser_status_cached(ttl_s: float = 120.0) -> dict[str, Any]:
    with _STATUS_LOCK:
        if _browser_cache["value"] is not None and time.time() - _browser_cache["at"] <= ttl_s:
            return dict(_browser_cache["value"])
    value = _browser_status()
    with _STATUS_LOCK:
        _browser_cache.update(at=time.time(), value=value)
    return dict(value)


def _browser_status() -> dict[str, Any]:
    try:
        spec = importlib.util.find_spec("crawl4ai")
    except ValueError:
        spec = None
    if spec is None:
        return {"ok": False, "detail": "crawl4ai is not installed"}
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = Path(p.chromium.executable_path)
            if exe.exists():
                return {"ok": True, "detail": "Chromium is installed"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"Could not check Chromium: {exc}"}
    return {"ok": False, "detail": "Chromium is missing. Run: intelligent-web-scraper setup"}


def _register_meta_routes(app: FastAPI) -> None:
    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        ok, detail = _llm_status_cached()
        return {
            "version": __version__,
            "llm": {"ok": ok, "detail": detail},
            "browser": _browser_status_cached(),
        }

    @app.get("/api/settings")
    def get_settings_api() -> dict[str, Any]:
        return config.settings_payload()

    @app.put("/api/settings")
    async def put_settings_api(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object")
        updates = body.get("values") if isinstance(body.get("values"), dict) else body
        errors = config.save_settings(updates)
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))
        invalidate_llm_status_cache()
        return config.settings_payload()


def _register_job_routes(
    app: FastAPI,
    database: Database,
    runner: Pipeline,
    pool: ThreadPoolExecutor,
    cancels_lock: threading.Lock,
    active_cancels: dict[str, threading.Event],
) -> None:
    def _run_job(job_id: str, options: ScrapeOptions, ev: threading.Event) -> None:
        try:
            params = inspect.signature(runner.run).parameters
            cancel_param = params.get("cancel_event")
            accepts_cancel = (
                cancel_param is not None
                and cancel_param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
            ) or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if accepts_cancel:
                runner.run(job_id, options, cancel_event=ev)
            else:
                runner.run(job_id, options)
        finally:
            with cancels_lock:
                active_cancels.pop(job_id, None)

    @app.post("/api/jobs")
    def create_job(req: JobRequest) -> dict[str, str]:
        try:
            url = resolve_source(req.url).location
        except UserError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        options = ScrapeOptions(
            url=url,
            fields=[f.strip() for f in req.fields if f.strip()] if req.fields else None,
            exclude=[f.strip() for f in req.exclude if f.strip()],
            field_match=req.field_match,
            login_mode=req.login_mode,
            max_pages=req.max_pages,
            max_records=req.max_records,
            respect_robots=req.respect_robots,
            force_browser=req.force_browser,
            regenerate_schema=req.regenerate_schema,
        )
        job_id = database.create_job(url, options.to_json())
        ev = threading.Event()
        with cancels_lock:
            active_cancels[job_id] = ev
        try:
            pool.submit(_run_job, job_id, options, ev)
        except BaseException:
            with cancels_lock:
                active_cancels.pop(job_id, None)
            raise
        return {"id": job_id}

    @app.post("/api/preview")
    def preview_url(req: PreviewRequest) -> dict[str, Any]:
        try:
            return runner.preview(req.url, respect_robots=req.respect_robots, force_browser=req.force_browser)
        except UserError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            from .fetch import FetchError

            if isinstance(exc, FetchError):
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            raise

    @app.post("/api/upload")
    async def upload(request: Request, name: str = "upload") -> dict[str, str]:
        """Store a file chosen in the browser (raw request body) so it can be scraped."""
        if any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise HTTPException(status_code=400, detail="File name must not contain control characters")
        safe = re.sub(r"[^\w.\- ]+", "_", Path(name).name).strip(" .")[:100] or "upload"
        if Path(safe).suffix.lower() not in SUPPORTED_EXT:
            raise HTTPException(
                status_code=400,
                detail="Unsupported file type. Supported: " + ", ".join(sorted(SUPPORTED_EXT)),
            )
        try:
            content_length = int(request.headers.get("content-length") or 0)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header") from exc
        if content_length < 0:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header")
        if content_length > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File is larger than 100 MB")
        folder = uploads_dir() / uuid.uuid4().hex[:12]
        folder.mkdir(parents=True)
        dest = folder / safe
        size = 0
        try:
            with dest.open("wb") as out:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail="File is larger than 100 MB")
                    out.write(chunk)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        if size == 0:
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(status_code=400, detail="The file is empty")
        return {"path": str(dest), "name": safe}

    @app.get("/api/jobs")
    def list_jobs() -> list[dict[str, Any]]:
        return database.list_jobs()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, limit: int = 1000) -> dict[str, Any]:
        job = database.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Unknown job")
        job["items"] = database.get_items(job_id, limit=max(1, min(limit, 5000)))
        return job

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, bool]:
        if database.get_job(job_id) is None:
            raise HTTPException(status_code=404, detail="Unknown job")
        with cancels_lock:
            ev = active_cancels.get(job_id)
        if ev is not None:
            ev.set()
        database.cancel_queued_job(job_id)
        return {"ok": True}

    @app.delete("/api/jobs/{job_id}")
    def delete_job_api(job_id: str) -> dict[str, bool]:
        outcome = database.delete_finished_job(job_id)
        if outcome == "not_found":
            raise HTTPException(status_code=404, detail="Unknown job")
        if outcome == "active":
            raise HTTPException(status_code=409, detail="Stop the running job before deleting it")
        return {"deleted": True}

    @app.get("/api/jobs/{job_id}/export")
    def export_job(job_id: str, format: str = "csv", q: str | None = None, cols: str | None = None) -> Response:
        if format not in EXPORTERS:
            raise HTTPException(status_code=400, detail="format must be csv, json or xlsx")
        if q is not None:
            _, q_err = _validate_text("q", q, max_len=200, allow_empty=True)
            if q_err:
                raise HTTPException(status_code=400, detail=q_err)
        col_list: list[str] | None = None
        if cols is not None:
            _, cols_err = _validate_text("cols", cols, max_len=500, allow_empty=True)
            if cols_err:
                raise HTTPException(status_code=400, detail=cols_err)
            col_list = [c.strip() for c in cols.split(",") if c.strip()]
        if database.get_job(job_id) is None:
            raise HTTPException(status_code=404, detail="Unknown job")
        render, mime, ext = EXPORTERS[format]
        items = filter_and_order(database.get_items(job_id), q=q, cols=col_list)
        body = render(items)
        return Response(
            body,
            media_type=mime,
            headers={"Content-Disposition": f'attachment; filename="intelligent-web-scraper-{job_id}.{ext}"'},
        )


def _register_preset_and_schema_routes(app: FastAPI, database: Database) -> None:
    @app.get("/api/presets")
    def list_presets_api() -> dict[str, Any]:
        return config.load_presets()

    @app.post("/api/presets")
    async def save_preset_api(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object")
        errors = config.save_preset(body.get("name"), body)
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))
        return {"ok": True, "presets": config.load_presets()}

    @app.delete("/api/presets")
    def delete_preset_query_api(name: str) -> dict[str, Any]:
        if not config.delete_preset(name):
            raise HTTPException(status_code=404, detail="Unknown preset")
        return {"ok": True, "presets": config.load_presets()}

    @app.delete("/api/presets/{name:path}")
    def delete_preset_api(name: str) -> dict[str, Any]:
        if not config.delete_preset(name):
            raise HTTPException(status_code=404, detail="Unknown preset")
        return {"ok": True, "presets": config.load_presets()}

    @app.get("/api/schemas")
    def list_schemas() -> list[dict[str, Any]]:
        return database.list_schemas()

    @app.delete("/api/schemas")
    def delete_schema(key: str) -> dict[str, bool]:
        return {"deleted": database.delete_schema(key)}

    @app.get("/api/session")
    def get_session() -> dict[str, Any]:
        from .fetch import browser_profile_dir, has_saved_session

        return {"saved": has_saved_session(), "path": str(browser_profile_dir())}

    @app.delete("/api/session")
    def clear_session() -> dict[str, bool]:
        from .fetch import clear_browser_session

        return {"cleared": clear_browser_session()}


def create_app(db: Database | None = None, pipeline: Pipeline | None = None) -> FastAPI:
    database = db or Database()
    database.fail_stale_jobs()
    _cleanup_uploads()
    runner = pipeline or Pipeline(database)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="scrape")
    cancels_lock = threading.Lock()
    active_cancels: dict[str, threading.Event] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
        yield
        pool.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(
        title="IntelligentWebScraper", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan
    )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        msgs = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
            msg = str(err.get("msg", "Invalid input")).removeprefix("Value error, ")
            msgs.append(f"{loc}: {msg}" if loc else msg)
        return JSONResponse({"detail": "; ".join(msgs) or "Invalid request"}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled_error_handler(_: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    @app.middleware("http")
    async def local_only(request: Request, call_next):  # type: ignore[no-untyped-def]
        # Blocks DNS-rebinding and cross-site requests from web pages you visit.
        host = request.headers.get("host", "").strip()
        if _hostname(host) not in LOCAL_HOSTS:
            return JSONResponse({"detail": "Forbidden host"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and origin.split("://", 1)[-1].rstrip("/").lower() != host.lower():
            return JSONResponse({"detail": "Forbidden origin"}, status_code=403)
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
        )
        return resp

    _register_meta_routes(app)
    _register_job_routes(app, database, runner, pool, cancels_lock, active_cancels)
    _register_preset_and_schema_routes(app, database)
    return app


__all__ = ["create_app", "llm"]
