from __future__ import annotations

import io

from uce.model import Block, Document

# Page geometry used by the DOCX writer: US Letter with 1" margins gives a
# 6.5" x 9" content area. Images larger than this are scaled down uniformly.
_MAX_WIDTH_PT = 468.0
_MAX_HEIGHT_PT = 648.0
# CSS/Word default screen resolution: 96 pixels per inch (0.75 pt per pixel).
_DISPLAY_DPI = 96.0

# Modes that Pillow can write to PNG without conversion.
_PNG_MODES = {"1", "L", "LA", "P", "RGB", "RGBA"}


def _exif_orientation(im) -> int | None:
    try:
        value = im.getexif().get(274)
        return int(value) if value is not None else None
    except Exception:
        return None


def _display_pixels(im) -> tuple[int, int]:
    """Pixel dimensions as displayed, accounting for EXIF orientation."""
    width, height = im.size
    if _exif_orientation(im) in (5, 6, 7, 8):
        width, height = height, width
    return int(width), int(height)


def _to_png(im) -> bytes:
    target = im
    if im.mode not in _PNG_MODES:
        has_alpha = "A" in im.getbands() or (
            im.mode == "P" and "transparency" in im.info
        )
        target = im.convert("RGBA" if has_alpha else "RGB")
    out = io.BytesIO()
    target.save(out, format="PNG")
    return out.getvalue()


def _display_size_pt(width_px: int, height_px: int) -> tuple[float, float]:
    scale = 72.0 / _DISPLAY_DPI
    width_pt = width_px * scale
    height_pt = height_px * scale
    if width_pt <= 0 or height_pt <= 0:
        return 1.0, 1.0
    fit = min(1.0, _MAX_WIDTH_PT / width_pt, _MAX_HEIGHT_PT / height_pt)
    return round(max(width_pt * fit, 1.0), 2), round(max(height_pt * fit, 1.0), 2)


def parse_image(content: bytes) -> Document:
    """Turn a standalone raster image into a one-block document.

    PNG and regular JPEG data is embedded byte-for-byte (no re-compression);
    other formats (GIF, BMP, WebP, TIFF, unusual JPEG color modes) are decoded
    and re-encoded as PNG so Word can display them.
    """
    if not content:
        raise ValueError("Empty image file")
    try:
        from PIL import Image, ImageOps
    except Exception as exc:  # pragma: no cover - Pillow is a dependency
        raise ValueError("Image conversion requires Pillow") from exc

    try:
        with Image.open(io.BytesIO(content)) as probe:
            probe.verify()
    except Exception as exc:
        raise ValueError("Invalid or corrupted image file") from exc

    try:
        with Image.open(io.BytesIO(content)) as im:
            fmt = (im.format or "").upper()
            width_px, height_px = _display_pixels(im)
            if fmt == "PNG":
                data, mime, ext = content, "image/png", "png"
            elif fmt == "JPEG" and im.mode in ("RGB", "L"):
                data, mime, ext = content, "image/jpeg", "jpg"
            else:
                im.load()
                frame = ImageOps.exif_transpose(im)
                data, mime, ext = _to_png(frame), "image/png", "png"
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Invalid or corrupted image file") from exc

    if not data:
        raise ValueError("Invalid or corrupted image file")

    width_pt, height_pt = _display_size_pt(width_px, height_px)
    block = Block(
        kind="image",
        image_name=f"image.{ext}",
        image_data=data,
        image_mime=mime,
        image_width=width_pt,
        image_height=height_pt,
        alignment="center",
    )
    return Document(blocks=[block])
