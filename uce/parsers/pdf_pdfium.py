"""pypdfium2-based PDF text/layout extraction.

This is the primary PDF backend.  It uses the pdfium engine (via pypdfium2)
for accurate text decoding and geometry, while reusing the lightweight
content-stream parser in ``uce.parsers.pdf`` only as a source of *color hints*
and ``TL`` leading values.

If pypdfium2 is unavailable or fails, ``parse_pdf`` falls back to the
heuristic content-stream parser in ``uce.parsers.pdf``.
"""

from __future__ import annotations

import bisect
import io
import math
import re

from uce.model import Block, Document, TableCell, TableRow, TextRun

_REPLACEMENT_CHARS = frozenset("\ufffd\ufffe\uffff\x00")
# Control characters / lone surrogates that are illegal in XML 1.0 and must
# never reach a writer (pdfium occasionally exposes glyph codes such as \x02).
_ILLEGAL_CTRL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")

# Font names / weights that indicate bold or italic styling.
_BOLD_NAME_HINTS = ("bold", "black", "heavy", "demi", "semibold")
_ITALIC_NAME_HINTS = ("italic", "oblique", "slanted")


def _clean_text(text: str) -> str:
    """Repair replacement characters and drop illegal control characters.

    A replacement char between two alphanumerics is almost always a hyphen
    (e.g. ``decision\\ufffemaking`` -> ``decision-making``); otherwise drop it.
    Control characters that are invalid in XML (e.g. ``\\x02`` emitted by
    pdfium for unmapped glyphs) are stripped.
    """
    if any(ch in _REPLACEMENT_CHARS for ch in text):
        out: list[str] = []
        n = len(text)
        for i, ch in enumerate(text):
            if ch in _REPLACEMENT_CHARS:
                prev = text[i - 1] if i > 0 else ""
                nxt = text[i + 1] if i + 1 < n else ""
                if prev.isalnum() and nxt.isalnum():
                    out.append("-")
                continue
            out.append(ch)
        text = "".join(out)
    if _ILLEGAL_CTRL_RE.search(text):
        text = _ILLEGAL_CTRL_RE.sub("", text)
    return text


def _font_style(font_obj, base_name: str) -> tuple[bool, bool]:
    name = (base_name or "").lower()
    weight = 0
    try:
        weight = int(font_obj.get_weight() or 0)
    except Exception:
        weight = 0
    bold = weight >= 600 or any(k in name for k in _BOLD_NAME_HINTS)
    italic = any(k in name for k in _ITALIC_NAME_HINTS)
    return bold, italic


# ---------------------------------------------------------------------------
# Color hints from content streams (legacy heuristic parser)
# ---------------------------------------------------------------------------

_HAS_TEXT_RE = re.compile(rb"(?<![A-Za-z])(?:Tj|TJ|T\*)(?![A-Za-z])")
_TL_AFTER_RE = re.compile(rb"([-+0-9.]+)\s+TL(?![A-Za-z])")
_TL_BEFORE_RE = re.compile(rb"(?<![A-Za-z])TL\s+([-+0-9.]+)")
_NUM = rb"[-+]?(?:\d+\.?\d*|\.\d+)"
_RG_RE = re.compile(rb"(?<![A-Za-z0-9.])(" + _NUM + rb")\s+(" + _NUM + rb")\s+(" + _NUM + rb")\s+rg(?![A-Za-z])")
_G_RE = re.compile(rb"(?<![A-Za-z0-9.])(" + _NUM + rb")\s+g(?![A-Za-z])")
_K_RE = re.compile(rb"(?<![A-Za-z0-9.])(" + _NUM + rb")\s+(" + _NUM + rb")\s+(" + _NUM + rb")\s+(" + _NUM + rb")\s+k(?![A-Za-z])")

_HINT_CELL = 8.0


def _has_nonblack_color(stream: bytes) -> bool:
    """Cheap scan: does the stream set a non-black *fill* color?"""
    try:
        for m in _RG_RE.finditer(stream):
            if any(abs(float(v)) > 1e-6 for v in m.groups()):
                return True
        for m in _G_RE.finditer(stream):
            if abs(float(m.group(1))) > 1e-6:
                return True
        for m in _K_RE.finditer(stream):
            vals = [float(v) for v in m.groups()]
            # CMYK black is (0, 0, 0, 1).
            if any(abs(v) > 1e-6 for v in vals[:3]) or vals[3] < 0.999:
                return True
    except ValueError:
        pass
    return False


def _bucket_hint_lines(lines: list[dict]) -> dict[tuple[int, int], list[int]]:
    buckets: dict[tuple[int, int], list[int]] = {}
    for idx, hl in enumerate(lines):
        key = (int(hl["x"] // _HINT_CELL), int(hl["y"] // _HINT_CELL))
        buckets.setdefault(key, []).append(idx)
    return buckets


def _collect_color_hints(content: bytes) -> list[dict]:
    """Parse streams that set colors/TL into position-keyed hints."""
    from uce.parsers.pdf import _extract_streams, _parse_content_items

    hints: list[dict] = []
    try:
        streams = _extract_streams(content)
    except Exception:
        return hints
    for stream in streams:
        if not _HAS_TEXT_RE.search(stream):
            continue
        # Only streams that set a non-black fill color or a TL leading are
        # useful as hints (black text is already the default).
        has_color = _has_nonblack_color(stream)
        has_tl = bool(_TL_AFTER_RE.search(stream) or _TL_BEFORE_RE.search(stream))
        if not has_color and not has_tl:
            continue
        try:
            lines = _parse_content_items(stream)
        except Exception:
            continue
        hint_lines: list[dict] = []
        for line in lines:
            y = line.get("y")
            x = line.get("x")
            items = line.get("items") or []
            if y is None or x is None or not items:
                continue
            hint_lines.append({
                "x": float(x),
                "y": float(y),
                "items": items,
                "len": sum(max(1, len(it.get("text") or "")) for it in items),
            })
        if not hint_lines:
            continue
        tl = None
        m = _TL_AFTER_RE.search(stream) or _TL_BEFORE_RE.search(stream)
        if m:
            try:
                val = float(m.group(1))
                if 0 < val < 500:
                    tl = val
            except ValueError:
                pass
        # Coarse cell keys (with 3x3 neighbourhood so page lines close to a
        # hint line always hit): used as a fast upper bound for matching.
        keys: set[tuple[int, int]] = set()
        # Exact rounded positions -> list of hint line lengths (for detailed scoring).
        pos: dict[tuple[int, int], list[int]] = {}
        for hl in hint_lines:
            gx, gy = int(hl["x"] // _HINT_CELL), int(hl["y"] // _HINT_CELL)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    keys.add((gx + dx, gy + dy))
            pk = (int(round(hl["x"])), int(round(hl["y"])))
            pos.setdefault(pk, []).append(hl["len"])
        hints.append({
            "lines": hint_lines,
            "tl": tl,
            "buckets": _bucket_hint_lines(hint_lines),
            "keys": keys,
            "pos": pos,
        })
    return hints


def _hint_match_score(sample: list[dict], hint: dict, needed: int) -> float:
    """Fraction of sample lines matching hint line position and text length.

    Matching length (garbled text keeps character counts) makes the score
    far more discriminative between pages with identical layouts.
    """
    pos = hint["pos"]
    total = len(sample)
    matched = 0
    for i, ln in enumerate(sample):
        lx, ly = ln["left"], ln["y"]
        ix, iy = int(round(lx)), int(round(ly))
        llen = ln.get("len", 0)
        found = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                lens = pos.get((ix + dx, iy + dy))
                if not lens:
                    continue
                for hlen in lens:
                    if abs(hlen - llen) <= max(3.0, 0.2 * max(hlen, llen)):
                        found = True
                        break
                if found:
                    break
            if found:
                break
        if found:
            matched += 1
        # Abort early when this hint can no longer reach `needed` matches.
        if matched + (total - i - 1) < needed:
            return -1.0
    return matched / total if total else 0.0


def _assign_hints(pages: list[dict], hints: list[dict]) -> dict[int, dict]:
    """Match hint streams to pages by comparing line positions/lengths."""
    if not hints:
        return {}
    # Inverted index: coarse cell key -> hint ids that have a line nearby.
    index: dict[tuple[int, int], list[int]] = {}
    for hi, hint in enumerate(hints):
        for k in hint.get("keys", ()):
            index.setdefault(k, []).append(hi)
    assignments: dict[int, dict] = {}
    used: set[int] = set()
    for pi, page in enumerate(pages):
        lines = page.get("lines") or []
        if not lines:
            continue
        sample = lines[:150]
        total = len(sample)
        # Upper bound on the detailed match score: fraction of sample line
        # cells that contain (or neighbour) any line of the hint.
        counts: dict[int, int] = {}
        for ln in sample:
            key = (int(ln["left"] // _HINT_CELL), int(ln["y"] // _HINT_CELL))
            for hi in index.get(key, ()):
                if hi not in used:
                    counts[hi] = counts.get(hi, 0) + 1
        candidates = [(c / total, hi) for hi, c in counts.items() if c / total >= 0.35]
        candidates.sort(key=lambda t: (-t[0], abs(t[1] - pi)))
        best_idx = -1
        best_score = 0.0
        for upper, hi in candidates:
            # The detailed score can never exceed the coarse upper bound.
            if best_idx != -1 and upper < best_score - 1e-9:
                break
            needed = int(round(best_score * total))
            score = _hint_match_score(sample, hints[hi], needed)
            if score < 0:
                continue
            if score > best_score + 1e-9 or (
                abs(score - best_score) <= 1e-9 and score > 0 and
                (best_idx == -1 or abs(hi - pi) < abs(best_idx - pi))
            ):
                best_score = score
                best_idx = hi
        if best_idx >= 0 and best_score >= 0.35:
            used.add(best_idx)
            assignments[pi] = hints[best_idx]
    return assignments


def _hint_line_for(hint: dict, x: float, y: float, tol: float = 8.0) -> dict | None:
    best = None
    best_d = 1e18
    buckets = hint["buckets"]
    hlines = hint["lines"]
    gx, gy = int(x // _HINT_CELL), int(y // _HINT_CELL)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for idx in buckets.get((gx + dx, gy + dy), ()):
                hl = hlines[idx]
                ax = abs(hl["x"] - x)
                ay = abs(hl["y"] - y)
                if ax <= tol and ay <= tol:
                    d = ax + ay
                    if d < best_d:
                        best_d = d
                        best = hl
    return best


def _color_for_offset(hint_line: dict | None, frac: float) -> str | None:
    if not hint_line:
        return None
    items = hint_line.get("items") or []
    if not items:
        return None
    total = sum(max(1, len(it.get("text") or "")) for it in items)
    pos = 0
    frac = min(max(frac, 0.0), 0.999999)
    target = frac * total
    for it in items:
        ln = max(1, len(it.get("text") or ""))
        if target < pos + ln:
            return it.get("color") or "000000"
        pos += ln
    return items[-1].get("color") or "000000"


# ---------------------------------------------------------------------------
# Page extraction
# ---------------------------------------------------------------------------

def _is_text_object(otype) -> bool:
    # pypdfium2 PdfObject.type == 1 for text objects.
    try:
        return int(otype) == 1
    except Exception:
        return False


def _is_path_object(otype) -> bool:
    try:
        return int(otype) == 2
    except Exception:
        return False


def _is_image_object(otype) -> bool:
    try:
        return int(otype) == 3
    except Exception:
        return False


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _image_data_from_bitmap(obj) -> tuple[bytes, str, str] | None:
    """Fallback: rasterise the image via pdfium and encode as PNG."""
    try:
        from PIL import Image
    except Exception:
        Image = None  # type: ignore[assignment]
    try:
        bitmap = obj.get_bitmap(render=False)
    except Exception:
        return None
    try:
        if Image is not None:
            im = bitmap.to_pil()
            out = io.BytesIO()
            if im.mode not in ("RGB", "RGBA", "L"):
                im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
            im.save(out, format="PNG")
            return out.getvalue(), "image/png", "png"
        # Without Pillow, fall back to BMP/raw is not portable; try NumPy-free
        # access via to_numpy is also unavailable; give up gracefully.
        return None
    except Exception:
        return None
    finally:
        try:
            bitmap.close()
        except Exception:
            pass


def _extract_image_object(obj) -> tuple[bytes, str, str] | None:
    """Extract an embedded PDF image, preferring its original JPEG/PNG data."""
    if obj is None:
        return None
    buf = io.BytesIO()
    data = b""
    try:
        obj.extract(buf, fb_format="png")
        data = buf.getvalue()
    except Exception:
        data = b""
    if data:
        if data[:3] == b"\xff\xd8\xff":
            return data, "image/jpeg", "jpg"
        if data[:8] == _PNG_MAGIC:
            return data, "image/png", "png"
        # Other encodings (e.g. JPEG 2000) are not supported by Word: convert.
        try:
            from PIL import Image

            im = Image.open(io.BytesIO(data))
            out = io.BytesIO()
            if im.mode not in ("RGB", "RGBA", "L"):
                im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
            im.save(out, format="PNG")
            return out.getvalue(), "image/png", "png"
        except Exception:
            pass
    return _image_data_from_bitmap(obj)


def _cluster(values: list[float], tol: float) -> list[float]:
    out: list[float] = []
    for v in sorted(values):
        if out and abs(v - out[-1]) <= tol:
            continue
        out.append(v)
    return out


def _extract_page(page, page_index: int = 0) -> dict:
    textpage = page.get_textpage()
    width = float(page.get_width())
    height = float(page.get_height())
    items: list[dict] = []
    images: list[dict] = []
    h_rules: list[tuple[float, float, float]] = []  # (y, x1, x2)
    v_rules: list[tuple[float, float, float]] = []  # (x, y1, y2)
    try:
        objects = list(page.get_objects())
    except Exception:
        objects = []
    image_count = 0
    for obj in objects:
        try:
            otype = obj.type
        except Exception:
            continue
        if _is_text_object(otype):
            try:
                obj.textpage = textpage
                raw_text = obj.extract()
            except Exception:
                continue
            text = _clean_text(raw_text or "")
            if not text.strip():
                continue
            try:
                mat = obj.get_matrix()
                bx = float(mat.e)
                by = float(mat.f)
                bounds = obj.get_bounds()
                left, bottom, right, top = (float(v) for v in bounds)
                size = float(obj.get_font_size() or 0.0)
                # get_font_size() is in text space; scale by the text matrix
                # to get the effective size on the page.
                scale = math.hypot(float(mat.a), float(mat.b))
                if scale > 1e-6:
                    size *= scale
            except Exception:
                continue
            if size <= 0:
                continue
            try:
                font = obj.get_font()
                base = font.get_base_name() if font is not None else ""
                bold, italic = _font_style(font, base)
            except Exception:
                bold, italic = False, False
            # `x`/`y` from the text matrix: baseline origin of the run.
            if bx <= 0 and left > 0:
                bx = left
            items.append({
                "x": bx,
                "y": by,
                "left": min(left, bx) if bx else left,
                "right": max(right, bx),
                "size": size,
                "text": text,
                "bold": bold,
                "italic": italic,
            })
        elif _is_path_object(otype):
            try:
                l, b, r, t = (float(v) for v in obj.get_bounds())
            except Exception:
                continue
            w = r - l
            h = t - b
            # Thin shapes only: horizontal / vertical rules (stroke width included).
            if 0 < h <= 3.5 and w >= 15:
                h_rules.append(((b + t) / 2.0, l, r))
            elif 0 < w <= 3.5 and h >= 8:
                v_rules.append(((l + r) / 2.0, b, t))
        elif _is_image_object(otype):
            try:
                l, b, r, t = (float(v) for v in obj.get_bounds())
                disp_w = r - l
                disp_h = t - b
            except Exception:
                continue
            if disp_w < 2.0 or disp_h < 2.0:
                continue
            try:
                px_w, px_h = obj.get_px_size()
            except Exception:
                px_w, px_h = 0, 0
            if px_w <= 0 or px_h <= 0:
                continue
            extracted = _extract_image_object(obj)
            if not extracted:
                continue
            data, mime, ext = extracted
            if not data:
                continue
            image_count += 1
            images.append({
                "left": l,
                "bottom": b,
                "right": r,
                "top": t,
                "width": disp_w,
                "height": disp_h,
                "data": data,
                "mime": mime,
                "name": f"pdf_p{page_index + 1}_img{image_count}.{ext}",
            })
    try:
        textpage.close()
    except Exception:
        pass
    return {
        "width": width,
        "height": height,
        "items": items,
        "images": images,
        "h_rules": h_rules,
        "v_rules": v_rules,
    }


def _group_lines(items: list[dict]) -> list[dict]:
    """Group text items into lines by baseline, sorted top-to-bottom."""
    items_sorted = sorted(items, key=lambda it: (-it["y"], it["x"]))
    groups: list[dict] = []
    for it in items_sorted:
        target = None
        for ln in reversed(groups[-4:]):
            tol = max(1.2, 0.3 * max(it["size"], ln["size"]))
            if abs(ln["y"] - it["y"]) <= tol:
                target = ln
                break
        if target is None:
            target = {"y": it["y"], "size": it["size"], "items": []}
            groups.append(target)
        target["items"].append(it)
        if it["size"] > target["size"]:
            target["size"] = it["size"]

    lines: list[dict] = []
    for grp in groups:
        its = sorted(grp["items"], key=lambda it: it["left"])
        # Merge items that are in the same line but may come from overlapping
        # text objects; assemble text with spacing based on horizontal gaps.
        runs_raw: list[dict] = []
        prev = None
        for it in its:
            if prev is not None:
                gap = it["left"] - prev["right"]
                thresh = max(1.0, 0.18 * max(it["size"], prev["size"]))
                if gap > thresh and runs_raw:
                    if not runs_raw[-1]["text"].endswith(" ") and not it["text"].startswith(" "):
                        runs_raw[-1]["text"] += " "
            runs_raw.append({"text": it["text"], "size": it["size"], "bold": it["bold"],
                             "italic": it["italic"], "left": it["left"], "right": it["right"],
                             "y": it["y"]})
            prev = it
        left = min(r["left"] for r in runs_raw)
        right = max(r["right"] for r in runs_raw)
        line = {
            "y": grp["y"],
            "size": grp["size"],
            "left": left,
            "right": right,
            "raw_runs": runs_raw,
            "len": sum(max(1, len(r["text"])) for r in runs_raw),
            "items": [{"left": r["left"], "right": r["right"], "text": r["text"]} for r in runs_raw],
        }
        text = "".join(r["text"] for r in runs_raw)
        if not text.strip():
            continue
        lines.append(line)
    lines.sort(key=lambda ln: (-ln["y"], ln["left"]))
    return lines


def _apply_hint(line: dict, hint: dict | None) -> None:
    """Attach colors (and TL leading) to a line's raw runs from hint data."""
    if not hint:
        return
    hl = _hint_line_for(hint, line["left"], line["y"])
    width = max(line["right"] - line["left"], 1e-6)
    for r in line["raw_runs"]:
        frac = (r["left"] - line["left"]) / width
        r["color"] = _color_for_offset(hl, frac) or "000000"


def _raw_run_to_textrun(r: dict) -> TextRun:
    if r.get("image_data"):
        return TextRun(
            text="",
            image_name=r.get("image_name"),
            image_data=r.get("image_data"),
            image_mime=r.get("image_mime"),
            image_width=r.get("image_width"),
            image_height=r.get("image_height"),
        )
    return TextRun(
        text=r["text"],
        bold=bool(r.get("bold")),
        italic=bool(r.get("italic")),
        font_size=round(float(r["size"]), 2) if r.get("size") else None,
        color=r.get("color") or "000000",
    )


def _raw_runs_to_textruns(raw_runs: list[dict]) -> list[TextRun]:
    return [_raw_run_to_textrun(r) for r in raw_runs]


# ---------------------------------------------------------------------------
# Vector tables
# ---------------------------------------------------------------------------

def _connected_grids(h_rules: list[tuple[float, float, float]],
                     v_rules: list[tuple[float, float, float]],
                     tol: float = 1.5) -> list[dict]:
    """Group intersecting rule segments into independent grid components."""
    n_h = len(h_rules)
    n_v = len(v_rules)
    if n_h == 0 or n_v == 0:
        return []
    parent = list(range(n_h + n_v))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for hi, (hy, hx1, hx2) in enumerate(h_rules):
        for vi, (vx, vy1, vy2) in enumerate(v_rules):
            if hx1 - tol <= vx <= hx2 + tol and vy1 - tol <= hy <= vy2 + tol:
                union(hi, n_h + vi)
    comps: dict[int, dict] = {}
    for hi in range(n_h):
        comps.setdefault(find(hi), {"h": [], "v": []})["h"].append(h_rules[hi])
    for vi in range(n_v):
        root = find(n_h + vi)
        if root in comps:
            comps[root]["v"].append(v_rules[vi])
    return list(comps.values())


def _run_visual_extents(runs: list[dict]) -> list[tuple[float, float, float, float]]:
    """Return ``(left, right, baseline_y, size)`` for visible text in runs.

    Leading/trailing spaces are discounted so they do not distort alignment
    detection inside table cells.
    """
    out: list[tuple[float, float, float, float]] = []
    for r in runs:
        text = r.get("text", "")
        if not text.strip():
            continue
        size = float(r.get("size") or 0.0) or 9.0
        left = float(r["left"])
        right = float(r["right"])
        space_w = 0.25 * size
        lead = len(text) - len(text.lstrip(" "))
        trail = len(text) - len(text.rstrip(" "))
        if lead:
            left = min(right - 1.0, left + lead * space_w)
        if trail:
            right = max(left + 1.0, right - trail * space_w)
        out.append((left, right, float(r.get("y", 0.0)), size))
    return out


def _cell_horizontal_alignment(x0: float, x1: float,
                               extents: list[tuple[float, float, float, float]]) -> str:
    if not extents:
        return "left"
    width = x1 - x0
    if width <= 0:
        return "left"
    text_left = min(e[0] for e in extents)
    text_right = max(e[1] for e in extents)
    left_gap = text_left - x0
    right_gap = x1 - text_right
    min_pad = max(6.0, 0.12 * width)
    if left_gap >= min_pad and right_gap >= min_pad:
        if abs(left_gap - right_gap) <= max(1.5, 0.04 * width):
            return "center"
    if (
        left_gap > max(8.0, 0.25 * width)
        and right_gap <= max(6.0, 0.12 * width)
        and left_gap >= 2.5 * max(right_gap, 0.5)
    ):
        return "right"
    return "left"


def _cell_vertical_alignment(y0: float, y1: float,
                             extents: list[tuple[float, float, float, float]]) -> str:
    if not extents:
        return "top"
    height = y1 - y0
    if height <= 0:
        return "top"
    text_top = max(e[2] + 0.76 * e[3] for e in extents)
    text_bottom = min(e[2] - 0.24 * e[3] for e in extents)
    top_gap = y1 - text_top
    bottom_gap = text_bottom - y0
    if (
        top_gap >= max(2.0, 0.15 * height)
        and bottom_gap >= max(2.0, 0.15 * height)
        and abs(top_gap - bottom_gap) <= max(1.5, 0.08 * height)
    ):
        return "center"
    if top_gap >= max(3.0, 0.20 * height) and bottom_gap < max(1.5, 0.10 * height):
        return "bottom"
    return "top"


def _build_grid(lines: list[dict], comp: dict) -> dict | None:
    ys = _cluster([r[0] for r in comp["h"]], 1.6)
    xs = _cluster([r[0] for r in comp["v"]], 1.6)
    if len(ys) < 2 or len(xs) < 2:
        return None
    nrows = len(ys) - 1
    ncols = len(xs) - 1
    if nrows > 300 or ncols > 80:
        return None
    cells: list[list[list[dict]]] = [[[] for _ in range(ncols)] for _ in range(nrows)]
    table_lines: set[int] = set()
    for idx, ln in enumerate(lines):
        cx = (ln["left"] + ln["right"]) / 2.0
        y = ln["y"]
        if not (xs[0] <= cx <= xs[-1]):
            continue
        if not (ys[0] <= y <= ys[-1]):
            continue
        table_lines.add(idx)
        # Assign individual runs to cells so a line spanning several columns
        # (cells sharing one baseline) is split across the right cells.
        for r in ln["raw_runs"]:
            rcx = (r["left"] + r["right"]) / 2.0
            ry = r.get("y", y)
            if not (xs[0] <= rcx <= xs[-1]):
                continue
            col = bisect.bisect_right(xs, rcx) - 1
            row = bisect.bisect_right(ys, ry) - 1
            if 0 <= row < nrows and 0 <= col < ncols:
                cells[row][col].append(r)
    if not table_lines:
        return None
    text_rows = sum(1 for r in range(nrows) if any(cells[r][c] for c in range(ncols)))
    text_cols = sum(1 for c in range(ncols) if any(cells[r][c] for r in range(nrows)))
    if text_rows < 2 or text_cols < 2:
        return None
    rows: list[TableRow] = []
    # Rows are emitted top-to-bottom (ys are ascending, so iterate backwards).
    for r in range(nrows - 1, -1, -1):
        row = TableRow(height=round(ys[r + 1] - ys[r], 2))
        for c in range(ncols):
            cell_runs: list[TextRun] = []
            prev_y = None
            prev_size = 12.0
            raw_cell_runs = sorted(cells[r][c], key=lambda rr: (-rr.get("y", 0.0), rr["left"]))
            for run in raw_cell_runs:
                ry = run.get("y", 0.0)
                size = float(run.get("size") or prev_size or 12.0)
                if prev_y is not None and abs(prev_y - ry) > max(1.2, 0.35 * max(prev_size, size)):
                    cell_runs.append(TextRun(text="\n"))
                cell_runs.append(_raw_run_to_textrun(run))
                prev_y = ry
                prev_size = size
            extents = _run_visual_extents(raw_cell_runs)
            x0, x1 = xs[c], xs[c + 1]
            y0, y1 = ys[r], ys[r + 1]
            row.cells.append(
                TableCell(
                    runs=cell_runs,
                    alignment=_cell_horizontal_alignment(x0, x1, extents),
                    vertical_alignment=_cell_vertical_alignment(y0, y1, extents),
                )
            )
        rows.append(row)
    col_widths = [round(xs[c + 1] - xs[c], 2) for c in range(ncols)]
    return {
        "top": max(ys),
        "bottom": min(ys),
        "left": min(xs),
        "right": max(xs),
        "ys": ys,
        "xs": xs,
        "lines": table_lines,
        "block": Block(kind="table", rows=rows, column_widths=col_widths),
    }


def _detect_tables(lines: list[dict], h_rules: list[tuple[float, float, float]],
                   v_rules: list[tuple[float, float, float]]) -> list[dict]:
    tables: list[dict] = []
    for comp in _connected_grids(h_rules, v_rules):
        table = _build_grid(lines, comp)
        if table is not None:
            tables.append(table)
    tables.sort(key=lambda t: -t["top"])
    return tables


class _BitmapSampler:
    """Sample RGB colors from a rendered pdfium page bitmap (page coordinates)."""

    def __init__(self, bitmap):
        self.buf = bitmap.buffer
        self.stride = int(bitmap.stride)
        self.width = int(bitmap.width)
        self.height = int(bitmap.height)
        self.nch = int(getattr(bitmap, "n_channels", 3) or 3)
        self.mode = str(getattr(bitmap, "mode", "BGR")).upper()

    def __call__(self, x: float, y: float) -> tuple[int, int, int] | None:
        col = int(x)
        row = self.height - 1 - int(y)
        if col < 0 or col >= self.width or row < 0 or row >= self.height:
            return None
        idx = row * self.stride + col * self.nch
        buf = self.buf
        if self.nch >= 3:
            c0, c1, c2 = buf[idx], buf[idx + 1], buf[idx + 2]
            if self.mode.startswith("BGR"):
                return (c2, c1, c0)
            return (c0, c1, c2)
        if self.nch == 1:
            v = buf[idx]
            return (v, v, v)
        return None


def _cell_shading(sampler, x0: float, y0: float, x1: float, y1: float) -> str | None:
    """Detect a filled cell background by sampling padding points of the cell."""
    w = x1 - x0
    h = y1 - y0
    if w < 6 or h < 4:
        return None
    dx = min(3.0, w * 0.2)
    dy = min(1.5, h * 0.2)
    midy = (y0 + y1) / 2.0
    points = [
        (x0 + dx, midy), (x1 - dx, midy),
        (x0 + dx, y1 - dy), (x1 - dx, y1 - dy),
        (x0 + dx, y0 + dy), (x1 - dx, y0 + dy),
    ]
    counts: dict[str, int] = {}
    order: list[str] = []
    for px, py in points:
        rgb = sampler(px, py)
        if rgb is None:
            continue
        r, g, b = rgb
        if r >= 245 and g >= 245 and b >= 245:
            continue  # white/paper background: no shading
        hexv = f"{r:02X}{g:02X}{b:02X}"
        if hexv not in counts:
            order.append(hexv)
        counts[hexv] = counts.get(hexv, 0) + 1
    if not counts:
        return None
    best = max(order, key=lambda k: counts[k])
    if counts[best] < 2:
        return None
    return best


def _apply_table_shading(tables: list[dict], page) -> None:
    """Set cell background colors on detected tables from the rendered page."""
    try:
        if int(page.get_rotation() or 0) != 0:
            return
    except Exception:
        return
    try:
        bitmap = page.render(scale=1.0)
    except Exception:
        return
    try:
        sampler = _BitmapSampler(bitmap)
        for t in tables:
            ys, xs = t["ys"], t["xs"]
            rows = t["block"].rows  # emitted top-to-bottom
            for ri, row in enumerate(rows):
                r = len(ys) - 2 - ri  # grid row index (ys ascending from bottom)
                if r < 0:
                    break
                y0, y1 = ys[r], ys[r + 1]
                for ci, cell in enumerate(row.cells):
                    if ci + 1 >= len(xs):
                        break
                    cell.shading = _cell_shading(sampler, xs[ci], y0, xs[ci + 1], y1)
    except Exception:
        pass
    finally:
        try:
            bitmap.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Page -> blocks
# ---------------------------------------------------------------------------

def _compute_alignments(lines: list[dict], page_width: float) -> None:
    if not lines:
        return
    body_left = min(ln["left"] for ln in lines)
    body_right = max(ln["right"] for ln in lines)
    body_center = (body_left + body_right) / 2.0
    body_width = max(body_right - body_left, 1.0)
    for ln in lines:
        left_gap = ln["left"] - body_left
        right_gap = body_right - ln["right"]
        center = (ln["left"] + ln["right"]) / 2.0
        aligns_left = abs(left_gap) <= 3.0
        aligns_right = abs(right_gap) <= 3.0
        if aligns_left and not aligns_right:
            ln["alignment"] = "left"
        elif aligns_right and not aligns_left:
            ln["alignment"] = "right"
        elif aligns_left and aligns_right:
            ln["alignment"] = "left"
        else:
            tol = max(3.0, 0.04 * body_width)
            if abs(center - body_center) <= tol:
                ln["alignment"] = "center"
            else:
                ln["alignment"] = "left"


def _attach_inline_images(lines: list[dict], images: list[dict]) -> list[dict]:
    """Attach small images sitting inside a text line as inline runs.

    Returns the images that are not inline (standalone figures/icons).
    """
    if not images:
        return []
    remaining: list[dict] = []
    inline_by_line: dict[int, list[dict]] = {}
    for img in images:
        w = float(img.get("width") or 0.0)
        h = float(img.get("height") or 0.0)
        cx = (float(img.get("left") or 0.0) + float(img.get("right") or 0.0)) / 2.0
        cy = (float(img.get("bottom") or 0.0) + float(img.get("top") or 0.0)) / 2.0
        best_idx = None
        best_dist = None
        for idx, ln in enumerate(lines):
            if not ln["raw_runs"]:
                continue
            size = max(float(ln.get("size") or 0.0), 4.0)
            # Only small glyph-like images can live inside a text line.
            if h > max(2.4 * size, 14.0) or w > max(4.5 * size, 60.0):
                continue
            if not (ln["left"] - 1.5 * size <= cx <= ln["right"] + 1.5 * size):
                continue
            # Vertical overlap with the text band of the line.
            band_bottom = ln["y"] - 0.35 * size
            band_top = ln["y"] + 1.05 * size
            if img["bottom"] > band_top or img["top"] < band_bottom:
                continue
            dist = abs(cy - (ln["y"] + 0.3 * size))
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx is None:
            remaining.append(img)
        else:
            inline_by_line.setdefault(best_idx, []).append(img)

    for idx, imgs in inline_by_line.items():
        ln = lines[idx]
        runs = ln["raw_runs"]
        for img in imgs:
            runs.append({
                "text": "",
                "size": ln.get("size") or 10.0,
                "bold": False,
                "italic": False,
                "left": float(img.get("left") or 0.0),
                "right": float(img.get("right") or 0.0),
                "y": ln["y"],
                "image_name": img.get("name"),
                "image_data": img.get("data"),
                "image_mime": img.get("mime"),
                "image_width": float(img.get("width") or 0.0),
                "image_height": float(img.get("height") or 0.0),
            })
        runs.sort(key=lambda r: r["left"])
    return remaining


def _page_blocks(page_data: dict, hint: dict | None, page=None) -> list[Block]:
    lines = page_data["lines"]
    images = list(page_data.get("images") or [])
    if not lines and not images:
        return []
    tables: list[dict] = []
    table_line_ids: set[int] = set()
    tl = hint.get("tl") if hint else None
    if lines:
        _compute_alignments(lines, page_data["width"])
        for ln in lines:
            _apply_hint(ln, hint)
        images = _attach_inline_images(lines, images)

        tables = _detect_tables(lines, page_data["h_rules"], page_data["v_rules"])
        page_width = float(page_data.get("width") or 612.0)
        for t in tables:
            blk = t["block"]
            table_width = t["right"] - t["left"]
            table_center = (t["left"] + t["right"]) / 2.0
            right_edge_gap = page_width - t["right"]
            if (
                table_width < 0.9 * page_width
                and abs(table_center - page_width / 2.0) <= max(4.0, 0.03 * page_width)
            ):
                blk.alignment = "center"
            elif (
                right_edge_gap <= max(4.0, 0.12 * page_width)
                and t["left"] >= 2.0 * max(right_edge_gap, 1.0)
            ):
                blk.alignment = "right"
            else:
                blk.alignment = "left"
        if tables and page is not None:
            _apply_table_shading(tables, page)
        for t in tables:
            table_line_ids.update(t["lines"])

    # Events ordered top-to-bottom: text lines, table blocks and images.
    events: list[tuple[float, int, str, object]] = []
    for idx, ln in enumerate(lines):
        if idx in table_line_ids:
            continue
        events.append((ln["y"], 0, "line", ln))
    for ti, t in enumerate(tables):
        events.append((t["top"], 1, "table", (ti, t)))
    for img in images:
        events.append((img["top"], 2, "image", img))
    events.sort(key=lambda ev: (-ev[0], ev[1]))

    blocks: list[Block] = []
    prev_line: dict | None = None
    for y, _tie, kind, payload in events:
        if kind == "table":
            blocks.append(payload[1]["block"])
            prev_line = None
            continue
        if kind == "image":
            img = payload  # type: ignore[assignment]
            blocks.append(
                Block(
                    kind="image",
                    image_name=img.get("name"),
                    image_data=img.get("data"),
                    image_mime=img.get("mime"),
                    image_width=img.get("width"),
                    image_height=img.get("height"),
                )
            )
            prev_line = None
            continue
        ln = payload  # type: ignore[assignment]
        runs = _raw_runs_to_textruns(ln["raw_runs"])
        block = Block(kind="paragraph", runs=runs, alignment=ln.get("alignment"))
        leading = None
        if tl is not None:
            leading = tl
        elif prev_line is not None:
            gap = prev_line["y"] - ln["y"]
            if gap > 0.2:
                base_size = max(prev_line["size"], ln["size"], 1.0)
                if gap <= 2.6 * base_size:
                    leading = round(gap, 2)
                else:
                    extra = gap - 1.2 * prev_line["size"]
                    if extra > 1.0:
                        block.spacing_before = round(extra, 2)
        if leading is not None:
            block.leading = round(float(leading), 2)
        blocks.append(block)
        prev_line = ln
    return blocks


def parse_pdf_with_pdfium(content: bytes) -> Document | None:
    """Extract a Document from PDF bytes using pypdfium2.

    Returns None when pdfium cannot be used (not installed / failed to open)
    or produces no text, so the caller can fall back to the legacy parser.
    """
    try:
        import pypdfium2 as pdfium
    except Exception:
        return None

    try:
        doc = pdfium.PdfDocument(content)
    except Exception:
        return None

    try:
        try:
            num_pages = len(doc)
        except Exception:
            num_pages = 0
        if num_pages <= 0:
            return None
        page_objs: list = []
        pages: list[dict] = []
        try:
            for pi in range(num_pages):
                try:
                    page = doc[pi]
                except Exception:
                    pages.append({"width": 612.0, "height": 792.0, "items": [],
                                  "images": [], "lines": [], "h_rules": [], "v_rules": []})
                    page_objs.append(None)
                    continue
                page_objs.append(page)
                data = _extract_page(page, pi)
                data["lines"] = _group_lines(data["items"])
                pages.append(data)
            if not any(p["lines"] or p.get("images") for p in pages):
                return None
            hints = _collect_color_hints(content)
            assignment = _assign_hints(pages, hints)
            blocks: list[Block] = []
            for pi, data in enumerate(pages):
                blocks.extend(_page_blocks(data, assignment.get(pi), page_objs[pi]))
            if not blocks:
                return None
            return Document(blocks=blocks)
        finally:
            for page in page_objs:
                try:
                    if page is not None:
                        page.close()
                except Exception:
                    pass
    except Exception:
        return None
    finally:
        try:
            doc.close()
        except Exception:
            pass
