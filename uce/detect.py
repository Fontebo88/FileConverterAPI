from __future__ import annotations

from pathlib import Path
import zipfile
import io

SUPPORTED = {"txt", "md", "html", "rtf", "docx", "pdf"}
# Standalone raster images accepted as input (converted into a document with
# the picture embedded; DOCX is the primary target).
IMAGE_FORMATS = {"png", "jpg", "gif", "bmp", "webp", "tiff"}
SUPPORTED_INPUTS = SUPPORTED | IMAGE_FORMATS

# Conservative size guard for in-memory parsing (bytes). Larger files are routed
# through the temp-file path by the storage layer, but we still cap total size.
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024  # 10 MB for Phase 1


def _normalize_format(value: str) -> str:
    fmt = value.lower().lstrip(".").strip()
    if fmt == "markdown":
        fmt = "md"
    if fmt == "htm":
        fmt = "html"
    if fmt in ("jpeg", "jpe", "jfif"):
        fmt = "jpg"
    if fmt == "tif":
        fmt = "tiff"
    return fmt


def _sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data.startswith(b"BM"):
        return "bmp"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    return None


def _is_docx_zip(data: bytes) -> bool:
    if not data.startswith(b"PK"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            return "word/document.xml" in names and "[Content_Types].xml" in names
    except Exception:
        return False


def sniff_format(data: bytes) -> str | None:
    """Best-effort content sniffing. Returns a format name or None."""
    if not data:
        return None
    if data.startswith(b"%PDF-"):
        return "pdf"
    if _is_docx_zip(data):
        return "docx"
    image_fmt = _sniff_image(data)
    if image_fmt:
        return image_fmt
    head = data[:8192].lstrip(b"\xef\xbb\xbf\r\n\t ")  # tolerate BOM/whitespace
    lower = head.lower()
    if lower.startswith(b"{\\rtf"):
        return "rtf"
    if lower.startswith(b"<!doctype html") or lower.startswith(b"<html") or lower.startswith(b"<body"):
        return "html"
    # Heuristic: HTML-like if it contains common tags near the start.
    if b"<html" in lower or (lower.startswith(b"<") and b">" in lower and b"</" in lower):
        return "html"
    return None


def detect_format(filename: str, data: bytes, declared_format: str | None = None) -> str:
    """Detect and validate the input format.

    - Uses filename extension as the primary declared type.
    - Sniffs initial bytes where applicable (RTF/HTML).
    - Rejects unsupported, empty, or suspicious binary content.
    - If an explicit declared_format is provided, it must match the extension.
    """
    if not data:
        raise ValueError("Empty file")

    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"File too large (max {MAX_DOCUMENT_BYTES} bytes for Phase 1)")

    extension = _normalize_format(Path(filename).suffix)
    if extension not in SUPPORTED_INPUTS:
        raise ValueError(f"Unsupported file format: .{extension or '(none)'}")

    if declared_format:
        declared = _normalize_format(declared_format)
        if declared not in SUPPORTED_INPUTS:
            raise ValueError(f"Unsupported declared format: {declared}")
        if declared != extension:
            raise ValueError(
                f"Declared format '{declared}' does not match file extension '{extension}'"
            )

    sniffed = sniff_format(data)

    # PDF has a strong signature and basic structure markers.
    if extension == "pdf":
        if sniffed != "pdf":
            raise ValueError("File does not appear to be a valid PDF")
        tail = data[-2048:]
        if b"%%EOF" not in tail and b"%%EOF" not in data:
            raise ValueError("Invalid PDF: missing EOF marker")
        return "pdf"

    # DOCX is a ZIP package with required OOXML parts.
    if extension == "docx":
        if sniffed != "docx":
            raise ValueError("File does not appear to be a valid DOCX package")
        return "docx"

    # RTF has a strong signature; enforce it.
    if extension == "rtf":
        if sniffed != "rtf":
            raise ValueError("File does not appear to be valid RTF")
        return "rtf"

    # Standalone images: enforce the binary signature matching the extension.
    if extension in IMAGE_FORMATS:
        if sniffed != extension:
            raise ValueError(f"File does not appear to be a valid {extension.upper()} image")
        return extension

    # If content clearly looks like a known binary format but extension says otherwise, reject.
    if sniffed == "pdf" and extension != "pdf":
        raise ValueError("File content looks like PDF but extension does not match")
    if sniffed == "docx" and extension != "docx":
        raise ValueError("File content looks like DOCX but extension does not match")
    if sniffed == "rtf" and extension != "rtf":
        raise ValueError("File content looks like RTF but extension does not match")
    if sniffed in IMAGE_FORMATS and extension not in IMAGE_FORMATS:
        raise ValueError(f"File content looks like {sniffed.upper()} image but extension does not match")

    # Reject obvious binary content for text formats.
    sample = data[:4096]
    if b"\x00" in sample:
        raise ValueError("Invalid text document: binary content detected")

    # For HTML extension, accept if sniffed as HTML or if it parses as text; be lenient.
    # For txt/md, any non-binary text is acceptable.
    return extension


def validate_target_format(target_format: str) -> str:
    fmt = _normalize_format(target_format)
    if fmt not in SUPPORTED:
        raise ValueError(f"Unsupported target format: {target_format}")
    return fmt
