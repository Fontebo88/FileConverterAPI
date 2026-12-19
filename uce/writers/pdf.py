from __future__ import annotations

from uce.model import Document, TextRun


def _pdf_escape(text: str) -> str:
    # PDF literal string escapes: backslash, parens. Encode as latin-1 where possible,
    # replace unsupported chars with '?' for Phase 1 basic writer.
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append(r"\\")
        elif ch == "(":
            out.append(r"\(")
        elif ch == ")":
            out.append(r"\)")
        elif ord(ch) < 32 or ord(ch) > 126:
            # Basic single-byte fallback; keep common latin-1 chars.
            if ord(ch) <= 255:
                out.append(f"\\{ord(ch):03o}")
            else:
                out.append("?")
        else:
            out.append(ch)
    return "".join(out)


def _font_name(bold: bool, italic: bool) -> str:
    if bold and italic:
        return "F4"
    if bold:
        return "F2"
    if italic:
        return "F3"
    return "F1"


def _wrap_plain(text: str, max_chars: int) -> list[str]:
    if text == "":
        return [""]
    words = text.split(" ")
    lines: list[str] = []
    cur = ""
    for word in words:
        candidate = word if not cur else cur + " " + word
        if len(candidate) <= max_chars:
            cur = candidate
        else:
            if cur:
                lines.append(cur)
            while len(word) > max_chars:
                lines.append(word[:max_chars])
                word = word[max_chars:]
            cur = word
    if cur or not lines:
        lines.append(cur)
    return lines


def _block_lines(block_kind: str, runs: list[TextRun], list_type: str | None, max_chars: int) -> list[list[tuple[str, str]]]:
    """Return wrapped lines as lists of (fontKey, text) segments."""
    # For simplicity, flatten runs to plain text for wrapping, then re-apply styles
    # by walking runs for non-heading/list-prefix cases. Headings are bold overall.
    if block_kind == "heading":
        plain = "".join(r.text for r in runs)
        wrapped = _wrap_plain(plain, max(20, max_chars - 4))
        return [[("F2", line)] for line in wrapped]

    prefix = ""
    if block_kind == "list_item":
        prefix = "- " if list_type != "ordered" else "1. "

    # Build styled character stream (char, font).
    chars: list[tuple[str, str]] = []
    for run in runs:
        font = _font_name(run.bold, run.italic)
        for ch in run.text:
            chars.append((ch, font))
    if not chars:
        chars = [(" ", "F1")]

    # Wrap by plain text boundaries.
    plain = "".join(ch for ch, _ in chars)
    wrapped = _wrap_plain(prefix + plain, max_chars)
    # Map wrapped lines back to fonts (prefix uses F1).
    result: list[list[tuple[str, str]]] = []
    pos = 0  # index in chars (without prefix)
    for wi, line in enumerate(wrapped):
        segments: list[tuple[str, str]] = []
        line_pos = 0
        if wi == 0 and prefix:
            # prefix
            segments.append(("F1", prefix))
            line_pos = len(prefix)
        elif wi > 0 and prefix:
            indent = "  "
            segments.append(("F1", indent))
            line_pos = len(indent)

        # Consume remaining chars for this line's content.
        content_len = len(line) - line_pos
        remaining = content_len
        while remaining > 0 and pos < len(chars):
            ch, font = chars[pos]
            # merge with previous segment if same font
            if segments and segments[-1][0] == font:
                segments[-1] = (font, segments[-1][1] + ch)
            else:
                segments.append((font, ch))
            pos += 1
            remaining -= 1
        # If wrapping consumed a space, skip it.
        if pos < len(chars) and chars[pos][0] == " " and (remaining <= 0):
            # skip space at wrap boundary
            pos += 1
        if not segments:
            segments = [("F1", "")]
        result.append(segments)

    # If there were leftover chars (shouldn't happen), append.
    if pos < len(chars):
        tail: list[tuple[str, str]] = []
        for ch, font in chars[pos:]:
            if tail and tail[-1][0] == font:
                tail[-1] = (font, tail[-1][1] + ch)
            else:
                tail.append((font, ch))
        if tail:
            result.append(tail)

    return result or [[("F1", "")]]


def write_pdf(document: Document) -> bytes:
    """Write a basic text PDF.

    Phase 1 basic writer: renders paragraphs/headings/list items using Helvetica
    fonts. Supports basic bold/italic font switching. This is not full layout
    fidelity (no images, tables, embedded fonts, or advanced pagination).
    """
    page_width = 612  # letter
    page_height = 792
    margin_left = 72
    margin_top = 72
    margin_bottom = 72
    font_size = 11
    leading = 14
    max_chars = 90

    # Build line items: (font_size, [(font, text), ...])
    line_items: list[tuple[int, list[tuple[str, str]]]] = []
    for block in document.blocks:
        if block.kind == "table":
            for row in block.rows:
                row_text = "\t".join(cell.text().replace("\n", " ") for cell in row.cells)
                for line in _wrap_plain(row_text, max_chars):
                    line_items.append((font_size, [("F1", line)]))
            line_items.append((font_size, [("F1", "")]))
            continue
        if block.kind == "image":
            label = block.image_name or "image"
            line_items.append((font_size, [("F3", f"[Image: {label}]")]))
            continue
        if block.kind == "heading":
            size = max(12, 20 - (min(max(block.level, 1), 6) - 1) * 2)
            for segs in _block_lines("heading", block.runs, block.list_type, max(20, max_chars - (size - font_size))):
                line_items.append((size, segs))
            line_items.append((font_size, [("F1", "")]))
        elif block.kind == "list_item":
            for segs in _block_lines("list_item", block.runs, block.list_type, max_chars):
                line_items.append((font_size, segs))
        else:
            for segs in _block_lines("paragraph", block.runs, None, max_chars):
                line_items.append((font_size, segs))

    if not line_items:
        line_items = [(font_size, [("F1", "")])]

    # Paginate lines.
    usable_height = page_height - margin_top - margin_bottom
    lines_per_page = max(1, int(usable_height // leading))
    pages: list[list[tuple[int, list[tuple[str, str]]]]] = []
    for i in range(0, len(line_items), lines_per_page):
        pages.append(line_items[i : i + lines_per_page])
    if not pages:
        pages = [[(font_size, [("F1", "")])]]

    objects: list[bytes] = []

    def add_obj(content: bytes) -> int:
        objects.append(content)
        return len(objects)  # 1-based object number

    # Reserve object numbers.
    catalog_id = add_obj(b"")
    pages_id = add_obj(b"")
    font_regular = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    font_bold = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    font_italic = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Oblique >>")
    font_bold_italic = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-BoldOblique >>")

    page_ids: list[int] = []
    content_ids: list[int] = []
    for page_lines in pages:
        cmds: list[str] = ["BT"]
        y = page_height - margin_top
        cmds.append(f"1 0 0 1 {margin_left} {y} Tm")
        cmds.append(f"/F1 {font_size} Tf {leading} TL")
        first = True
        current_font = "F1"
        current_size = font_size
        for size, segments in page_lines:
            if not first:
                cmds.append("T*")
            else:
                first = False
            if size != current_size:
                # font size will be set with first segment; ensure baseline.
                current_size = size
            line_parts: list[str] = []
            for font, text in segments:
                if font != current_font or size != current_size:
                    # flush pending parts as a single TJ/Tj sequence by emitting font switch
                    pass
                if font != current_font:
                    line_parts.append(f"/{font} {size} Tf")
                    current_font = font
                    current_size = size
                elif size != current_size:
                    line_parts.append(f"/{font} {size} Tf")
                    current_size = size
                line_parts.append(f"({ _pdf_escape(text) }) Tj")
            if not line_parts:
                line_parts.append(f"({ '' }) Tj")
            cmds.extend(line_parts)
        cmds.append("ET")
        stream = "\n".join(cmds).encode("latin-1", errors="replace")
        content_id = add_obj(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        content_ids.append(content_id)
        page_id = add_obj(b"")  # placeholder
        page_ids.append(page_id)

    # Fill page objects.
    for page_id, content_id in zip(page_ids, content_ids):
        objects[page_id - 1] = (
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 {page_width} {page_height}] "
            f"/Resources << /Font << /F1 {font_regular} 0 R /F2 {font_bold} 0 R /F3 {font_italic} 0 R /F4 {font_bold_italic} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("latin-1")

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("latin-1")
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("latin-1")

    # Assemble PDF with xref.
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]  # object 0
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode("latin-1"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_offset = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("latin-1")
    )
    return bytes(out)
