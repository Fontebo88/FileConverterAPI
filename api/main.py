from __future__ import annotations

import json
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from uce.detect import MAX_DOCUMENT_BYTES, SUPPORTED, SUPPORTED_INPUTS, validate_target_format
from uce.engine import convert_bytes
from uce.storage import load_stream

logging.basicConfig(
    level=os.getenv("UCE_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("uce.api")

app = FastAPI(
    title="UCE Conversion API",
    version="1.1.0",
    description="Private document conversion API (txt, md, html, rtf, docx, pdf; image inputs: png, jpg, gif, bmp, webp, tiff).",
)

# Allow cross-origin requests (e.g., the static conversion frontend).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

API_KEY = os.getenv("UCE_API_KEY")
RATE_LIMIT_REQUESTS = int(os.getenv("UCE_RATE_LIMIT_REQUESTS", "60"))
RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("UCE_RATE_LIMIT_WINDOW_SECONDS", "60"))
AUDIT_LOG_PATH = os.getenv("UCE_AUDIT_LOG_PATH")
_DEFAULT_MAX_UPLOAD = MAX_DOCUMENT_BYTES
if os.getenv("VERCEL"):
    # Vercel Functions cap request bodies at 4.5 MB. Keep a small multipart
    # margin so oversized uploads fail with a clear API error.
    _DEFAULT_MAX_UPLOAD = min(_DEFAULT_MAX_UPLOAD, 4_400_000)
MAX_UPLOAD_BYTES = int(os.getenv("UCE_MAX_UPLOAD_BYTES", str(_DEFAULT_MAX_UPLOAD)))
ALLOWED_TARGET_FORMATS = {
    f.strip().lower() for f in os.getenv("UCE_ALLOWED_TARGET_FORMATS", "").split(",") if f.strip()
}
_audit_lock = Lock()

CONTENT_TYPES = {
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "rtf": "application/rtf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}

_rate_lock = Lock()
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)

_FRONTEND_PATH = Path(__file__).resolve().parent.parent / "uce" / "conversion_frontend.html"


def _authorize(authorization: str | None) -> str:
    if not API_KEY:
        raise HTTPException(status_code=503, detail="API key not configured")
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization header")

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Invalid Authorization header")

    if not secrets.compare_digest(token, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid API key")
    return token


def _rate_limit_key(token: str, request: Request) -> str:
    # Use a token fingerprint (not the token itself) plus client IP for basic throttling.
    token_fp = secrets.token_hex(8) if not token else str(abs(hash(token)) % 10**10)
    client = request.client.host if request.client else "unknown"
    return f"{client}:{token_fp}"


def _enforce_rate_limit(key: str) -> None:
    if RATE_LIMIT_REQUESTS <= 0:
        return
    now = time.monotonic()
    window_start = now - RATE_LIMIT_WINDOW_SECONDS
    with _rate_lock:
        bucket = _rate_buckets[key]
        while bucket and bucket[0] < window_start:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT_REQUESTS:
            raise HTTPException(status_code=429, detail="Rate limit exceeded")
        bucket.append(now)


def _safe_download_name(upload_name: str | None, target_format: str) -> str:
    # Never trust the uploaded filename as an internal storage path.
    # We only extract a simple base name for the download response.
    base = "converted"
    if upload_name:
        candidate = Path(upload_name).stem
        # Keep only safe characters.
        cleaned = "".join(ch for ch in candidate if ch.isalnum() or ch in ("-", "_", " ")).strip()
        cleaned = cleaned[:80].strip()
        if cleaned:
            base = cleaned
    return f"{base}.{target_format}"


def _audit(event: dict) -> None:
    if not AUDIT_LOG_PATH:
        return
    path = Path(AUDIT_LOG_PATH)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False)
        with _audit_lock:
            with path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        logger.exception("audit_write_failed path=%s", AUDIT_LOG_PATH)


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or secrets.token_hex(8)
    request.state.request_id = request_id
    start = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request_failed request_id=%s method=%s path=%s", request_id, request.method, request.url.path)
        raise
    duration_ms = int((time.monotonic() - start) * 1000)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "request request_id=%s method=%s path=%s status=%s duration_ms=%s",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


@app.get("/", include_in_schema=False)
async def index() -> Response:
    if _FRONTEND_PATH.is_file():
        return FileResponse(_FRONTEND_PATH, media_type="text/html; charset=utf-8")
    return JSONResponse(
        {"service": "uce", "status": "ok", "health": "/health", "docs": "/docs"}
    )


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": "uce", "version": "1.1.0"}


@app.get("/api/v1/formats")
async def formats(request: Request, authorization: str | None = Header(default=None)) -> dict:
    token = _authorize(authorization)
    _enforce_rate_limit(_rate_limit_key(token, request))
    return {
        "supported_formats": sorted(SUPPORTED_INPUTS),
        "input_formats": sorted(SUPPORTED_INPUTS),
        "output_formats": sorted(SUPPORTED),
        "allowed_target_formats": sorted(ALLOWED_TARGET_FORMATS) if ALLOWED_TARGET_FORMATS else sorted(SUPPORTED),
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "notes": "DOCX and PDF are basic in the current phase; text formats have highest fidelity. "
                 "Images (png, jpg, gif, bmp, webp, tiff) are embedded when converting to docx.",
    }


@app.post("/api/v1/convert")
async def convert_file_endpoint(
    request: Request,
    file: UploadFile = File(...),
    target_format: str = Form(...),
    source_format: str | None = Form(default=None),
    authorization: str | None = Header(default=None),
) -> Response:
    token = _authorize(authorization)
    _enforce_rate_limit(_rate_limit_key(token, request))

    try:
        target = validate_target_format(target_format)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if ALLOWED_TARGET_FORMATS and target not in ALLOWED_TARGET_FORMATS:
        raise HTTPException(status_code=403, detail=f"Target format not allowed by policy: {target}")

    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")
    if len(file.filename) > 255:
        raise HTTPException(status_code=400, detail="Filename is too long")

    # Early size guard when Content-Length is present.
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_UPLOAD_BYTES + 1024 * 1024:
                raise HTTPException(status_code=413, detail="Upload too large")
        except ValueError:
            pass

    loaded = None
    started = time.monotonic()
    try:
        # Read upload into memory or a temp file (never using the uploaded name as a path).
        loaded = load_stream(file.file, filename=file.filename, max_bytes=MAX_UPLOAD_BYTES)
        output, target = convert_bytes(
            file.filename,
            loaded.data,
            target,
            declared_format=source_format,
        )
    except ValueError as exc:
        _audit({
            "ts": time.time(), "event": "conversion_failed", "request_id": getattr(request.state, "request_id", None),
            "filename": file.filename, "target": target_format, "error": str(exc),
        })
        if loaded is not None:
            loaded.cleanup()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        logger.exception("conversion_failed request_id=%s filename=%s target=%s", getattr(request.state, "request_id", "-"), file.filename, target)
        _audit({
            "ts": time.time(), "event": "conversion_error", "request_id": getattr(request.state, "request_id", None),
            "filename": file.filename, "target": target_format,
        })
        if loaded is not None:
            loaded.cleanup()
        raise HTTPException(status_code=500, detail="Conversion failed")
    finally:
        await file.close()

    download_name = _safe_download_name(file.filename, target)
    media_type = CONTENT_TYPES.get(target, "application/octet-stream")
    headers = {"Content-Disposition": f'attachment; filename="{download_name}"'}
    duration_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        "conversion_ok request_id=%s filename=%s target=%s bytes_in=%s bytes_out=%s duration_ms=%s",
        getattr(request.state, "request_id", "-"),
        file.filename,
        target,
        len(loaded.data) if loaded else 0,
        len(output),
        duration_ms,
    )
    _audit({
        "ts": time.time(), "event": "conversion_ok", "request_id": getattr(request.state, "request_id", None),
        "filename": file.filename, "target": target, "bytes_in": len(loaded.data) if loaded else 0,
        "bytes_out": len(output), "duration_ms": duration_ms,
    })
    if loaded is not None:
        loaded.cleanup()
    return Response(content=output, media_type=media_type, headers=headers)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "message": exc.detail,
                "status": exc.status_code,
                "request_id": getattr(request.state, "request_id", None),
            }
        },
    )
