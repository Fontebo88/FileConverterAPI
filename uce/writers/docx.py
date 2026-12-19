from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

from uce.model import Document, TextRun

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"

# Characters that are not allowed anywhere in XML 1.0 documents (control chars
# other than TAB/LF/CR, lone surrogates, U+FFFE/U+FFFF).
_XML_ILLEGAL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_HEX_COLOR_RE = re.compile(r"^[0-9A-Fa-f]{6}$")
_ALIGNMENTS = {"left", "center", "right"}


def _xml_text(text: str) -> str:
    # Preserve leading/trailing spaces with xml:space="preserve".
    text = _XML_ILLEGAL_RE.sub("", text)
    return escape(text).replace("\n", "")  # newlines handled as breaks


def _run_xml(run: TextRun, image_ctx: dict | None = None) -> str:
    parts: list[str] = ["<w:r>"]
    rpr_parts: list[str] = []
    # Child order follows the CT_RPr schema sequence: b, i, color, sz.
    if run.bold:
        rpr_parts.append("<w:b/>")
    if run.italic:
        rpr_parts.append("<w:i/>")
    if run.color and _HEX_COLOR_RE.match(run.color):
        rpr_parts.append(f'<w:color w:val="{run.color.upper()}"/>')
    if run.font_size is not None:
        # Word's w:sz is in half-points.
        sz = int(round(run.font_size * 2))
        if 2 <= sz <= 3276:
            rpr_parts.append(f'<w:sz w:val="{sz}"/>')
    if rpr_parts:
        parts.append("<w:rPr>" + "".join(rpr_parts) + "</w:rPr>")

    if run.image_data:
        rid = None
        if image_ctx is not None:
            rid = image_ctx.get("run_rids", {}).get(id(run))
        if rid:
            cx, cy = _emu_size(run.image_width, run.image_height)
            parts.append(
                _drawing_xml(rid, run.image_name or "image", cx, cy, _next_docpr_id(image_ctx))
            )
            parts.append("</w:r>")
            return "".join(parts)

    # Split on newlines into text + <w:br/>
    segments = run.text.split("\n")
    for i, seg in enumerate(segments):
        if seg:
            attrs = ' xml:space="preserve"' if seg.startswith(" ") or seg.endswith(" ") else ""
            parts.append(f"<w:t{attrs}>{_xml_text(seg)}</w:t>")
        if i < len(segments) - 1:
            parts.append("<w:br/>")
    if not segments:
        parts.append('<w:t xml:space="preserve"></w:t>')

    parts.append("</w:r>")
    return "".join(parts)


def _paragraph_xml(
    kind: str,
    runs: list[TextRun],
    level: int = 1,
    list_type: str | None = None,
    num_id: int | None = None,
    alignment: str | None = None,
    line_spacing: float | None = None,
    leading: float | None = None,
    spacing_before: float | None = None,
    spacing_after: float | None = None,
    image_ctx: dict | None = None,
) -> str:
    ppr_parts: list[str] = []
    if kind == "heading":
        style = f"Heading{min(max(level, 1), 6)}"
        ppr_parts.append(f"<w:pStyle w:val=\"{style}\"/>")
    elif kind == "list_item" and num_id is not None:
        ppr_parts.append("<w:pStyle w:val=\"ListParagraph\"/>")
        ppr_parts.append(f"<w:numPr><w:ilvl w:val=\"{max(0, level - 1)}\"/><w:numId w:val=\"{num_id}\"/></w:numPr>")
    else:
        ppr_parts.append("<w:pStyle w:val=\"Normal\"/>")
    # Line spacing / paragraph spacing (single w:spacing element; schema order
    # places w:spacing before w:jc).
    spacing_attrs: list[str] = []
    if leading is not None:
        # Absolute line height: w:line in twips (1 pt = 20 twips), lineRule="exact".
        spacing_attrs.append(f'w:line="{int(round(leading * 20))}"')
        spacing_attrs.append('w:lineRule="exact"')
    elif line_spacing is not None:
        # Multiple of 12pt: w:line = multiple * 240 (1 multiple = 12 pt).
        spacing_attrs.append(f'w:line="{int(round(line_spacing * 240))}"')
        spacing_attrs.append('w:lineRule="auto"')
    if spacing_before is not None:
        spacing_attrs.append(f'w:before="{int(round(spacing_before * 20))}"')
    if spacing_after is not None:
        spacing_attrs.append(f'w:after="{int(round(spacing_after * 20))}"')
    if spacing_attrs:
        ppr_parts.append("<w:spacing " + " ".join(spacing_attrs) + "/>")
    if alignment in _ALIGNMENTS:
        ppr_parts.append(f'<w:jc w:val="{alignment}"/>')

    ppr = f"<w:pPr>{''.join(ppr_parts)}</w:pPr>"
    body = "".join(_run_xml(r, image_ctx) for r in runs) if runs else '<w:r><w:t xml:space="preserve"></w:t></w:r>'
    return f"<w:p>{ppr}{body}</w:p>"


def _table_xml(block, image_ctx: dict | None = None) -> str:
    # Content width for Letter with 1" margins: 6.5in = 9360 twips.
    ncols = max((len(r.cells) for r in block.rows), default=0) or 1
    content_twips = 9360
    raw_widths = getattr(block, "column_widths", None) or []
    has_widths = len(raw_widths) == ncols and all(w > 0 for w in raw_widths)
    if has_widths:
        total_twips = sum(raw_widths) * 20.0
        scale = min(1.0, content_twips / total_twips)
        cols = [max(1, int(round(w * 20.0 * scale))) for w in raw_widths]
        target_w = max(1, min(content_twips, int(round(total_twips))))
    else:
        base = content_twips // ncols
        cols = [base] * ncols
        target_w = content_twips
    # Absorb rounding drift on the widest column so widths add up exactly.
    diff = target_w - sum(cols)
    if diff and cols:
        widest = max(range(len(cols)), key=lambda i: cols[i])
        cols[widest] = max(1, cols[widest] + diff)
    total_w = sum(cols)
    grid_xml = "<w:tblGrid>" + "".join(f'<w:gridCol w:w="{w}"/>' for w in cols) + "</w:tblGrid>"
    empty_para = '<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr></w:p>'
    rows_xml: list[str] = []
    for row in block.rows:
        cells_xml: list[str] = []
        cells = list(row.cells) + [None] * (ncols - len(row.cells))
        row_height = getattr(row, "height", None)
        tr_pr = ""
        if row_height is not None and row_height > 0:
            tr_pr = (
                f'<w:trPr><w:trHeight w:val="{max(1, int(round(row_height * 20)))}" '
                'w:hRule="atLeast"/></w:trPr>'
            )
        for ci, cell in enumerate(cells):
            runs = cell.runs if cell is not None and cell.runs else [TextRun(text="")]
            cell_align = getattr(cell, "alignment", None) if cell is not None else None
            jc = f'<w:jc w:val="{cell_align}"/>' if cell_align in _ALIGNMENTS else ""
            para = (
                f"<w:p><w:pPr><w:pStyle w:val=\"Normal\"/>{jc}</w:pPr>"
                f"{''.join(_run_xml(r, image_ctx) for r in runs)}</w:p>"
            )
            shd = ""
            shading = getattr(cell, "shading", None) if cell is not None else None
            if shading and _HEX_COLOR_RE.match(shading):
                shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{shading.upper()}"/>'
            valign = ""
            v_align = getattr(cell, "vertical_alignment", None) if cell is not None else None
            if v_align in ("top", "center", "bottom"):
                valign = f'<w:vAlign w:val="{v_align}"/>'
            cells_xml.append(
                f"<w:tc><w:tcPr><w:tcW w:w=\"{cols[ci]}\" w:type=\"dxa\"/>{shd}{valign}</w:tcPr>{para}</w:tc>"
            )
        rows_xml.append(f"<w:tr>{tr_pr}{''.join(cells_xml)}</w:tr>")
    table_jc = ""
    table_align = getattr(block, "alignment", None)
    if table_align in ("center", "right"):
        table_jc = f'<w:jc w:val="{table_align}"/>'
    tbl_pr = (
        "<w:tblPr>"
        f'<w:tblW w:w="{total_w}" w:type="dxa"/>'
        f"{table_jc}"
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        "</w:tblBorders>"
        '<w:tblLayout w:type="fixed"/>'
        "</w:tblPr>"
    )
    if not rows_xml:
        return empty_para
    return f"<w:tbl>{tbl_pr}{grid_xml}{''.join(rows_xml)}</w:tbl>"


def _emu_size(width_pt: float | None, height_pt: float | None) -> tuple[int, int]:
    """Convert display size in points to EMU (1pt = 12700 EMU)."""
    default = 1905000  # ~2 inches
    if width_pt and height_pt and width_pt > 0 and height_pt > 0:
        return max(1, int(round(width_pt * 12700))), max(1, int(round(height_pt * 12700)))
    if width_pt and width_pt > 0:
        cx = max(1, int(round(width_pt * 12700)))
        return cx, cx
    if height_pt and height_pt > 0:
        cy = max(1, int(round(height_pt * 12700)))
        return cy, cy
    return default, default


def _next_docpr_id(image_ctx: dict | None) -> int:
    if image_ctx is None:
        return 1
    value = int(image_ctx.get("next_id", 1))
    image_ctx["next_id"] = value + 1
    return value


def _drawing_xml(rid: str, name: str, cx: int, cy: int, doc_pr_id: int) -> str:
    # Minimal inline drawing. cx/cy in EMUs.
    safe_name = escape(_XML_ILLEGAL_RE.sub("", name))
    return (
        f'<w:drawing>'
        f'<wp:inline distT="0" distB="0" distL="0" distR="0" xmlns:wp="{WP_NS}">'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:docPr id="{doc_pr_id}" name="{safe_name}"/>'
        f'<a:graphic xmlns:a="{A_NS}">'
        f'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic xmlns:pic="{PIC_NS}">'
        f'<pic:nvPicPr><pic:cNvPr id="{doc_pr_id}" name="{safe_name}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}" xmlns:r="{R_NS}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        f"</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>"
    )


def _image_paragraph_xml(
    rid: str,
    name: str,
    cx: int = 1905000,
    cy: int = 1905000,
    doc_pr_id: int = 1,
    alignment: str | None = None,
) -> str:
    ppr = f'<w:pPr><w:jc w:val="{alignment}"/></w:pPr>' if alignment in _ALIGNMENTS else ""
    return f"<w:p>{ppr}<w:r>{_drawing_xml(rid, name, cx, cy, doc_pr_id)}</w:r></w:p>"


def _document_xml(document: Document, image_rids: dict[int, str], image_ctx: dict | None = None) -> tuple[str, bool, bool]:
    # Determine if we need numbering (ordered/unordered).
    has_unordered = any(b.kind == "list_item" and b.list_type != "ordered" for b in document.blocks)
    has_ordered = any(b.kind == "list_item" and b.list_type == "ordered" for b in document.blocks)

    body_parts: list[str] = []
    for idx, block in enumerate(document.blocks):
        if block.kind == "table":
            body_parts.append(_table_xml(block, image_ctx))
            continue
        if block.kind == "image":
            rid = image_rids.get(idx)
            if rid and block.image_data:
                cx, cy = _emu_size(getattr(block, "image_width", None), getattr(block, "image_height", None))
                body_parts.append(
                    _image_paragraph_xml(
                        rid,
                        block.image_name or "image",
                        cx,
                        cy,
                        _next_docpr_id(image_ctx),
                        alignment=block.alignment,
                    )
                )
            else:
                label = block.image_name or "image"
                body_parts.append(_paragraph_xml("paragraph", [TextRun(text=f"[Image: {label}]")]))
            continue
        num_id = None
        if block.kind == "list_item":
            num_id = 2 if block.list_type == "ordered" else 1
        body_parts.append(
            _paragraph_xml(
                block.kind,
                block.runs,
                level=block.level,
                list_type=block.list_type,
                num_id=num_id,
                alignment=block.alignment,
                line_spacing=block.line_spacing,
                leading=block.leading,
                spacing_before=block.spacing_before,
                spacing_after=block.spacing_after,
                image_ctx=image_ctx,
            )
        )

    # Word expects a paragraph after a table at the very end of the body, and
    # at least one block-level paragraph in an otherwise empty document.
    if not body_parts:
        body_parts.append('<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr></w:p>')
    elif document.blocks and document.blocks[-1].kind == "table" and body_parts[-1].startswith("<w:tbl>"):
        body_parts.append('<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr></w:p>')
    body = "".join(body_parts)
    sect = (
        "<w:sectPr>"
        '<w:pgSz w:w="12240" w:h="15840"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
        "</w:sectPr>"
    )
    xml = (
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
        f"<w:document xmlns:w=\"{W_NS}\" xmlns:r=\"{R_NS}\" "
        f"xmlns:wp=\"{WP_NS}\" xmlns:a=\"{A_NS}\" xmlns:pic=\"{PIC_NS}\">"
        f"<w:body>{body}{sect}</w:body>"
        "</w:document>"
    )
    return xml, has_unordered, has_ordered


def _content_types_xml(has_numbering: bool, image_exts: set[str]) -> str:
    overrides = [
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>',
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>',
    ]
    if has_numbering:
        overrides.append(
            '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
        )
    defaults = [
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
    ]
    for ext in sorted(image_exts):
        if ext in {"png"}:
            defaults.append('<Default Extension="png" ContentType="image/png"/>')
        elif ext in {"jpg", "jpeg"}:
            defaults.append(f'<Default Extension="{ext}" ContentType="image/jpeg"/>')
        elif ext == "gif":
            defaults.append('<Default Extension="gif" ContentType="image/gif"/>')
        elif ext == "webp":
            defaults.append('<Default Extension="webp" ContentType="image/webp"/>')
    return (
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
        "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">"
        + "".join(defaults)
        + "".join(overrides)
        + "</Types>"
    )


def _rels_xml() -> str:
    return (
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
        "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )


def _document_rels_xml(has_numbering: bool, image_targets: list[tuple[str, str]]) -> str:
    rels = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]
    if has_numbering:
        rels.append(
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
        )
    for rid, target in image_targets:
        rels.append(
            f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="{escape(target)}"/>'
        )
    return (
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
        "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
        + "".join(rels)
        + "</Relationships>"
    )


def _styles_xml() -> str:
    # Minimal styles for Normal and Heading1-6 and ListParagraph.
    styles = [
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>",
        f"<w:styles xmlns:w=\"{W_NS}\">",
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>',
        '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/></w:style>',
    ]
    sizes = {1: 32, 2: 28, 3: 26, 4: 24, 5: 22, 6: 20}
    for lvl in range(1, 7):
        styles.append(
            f'<w:style w:type="paragraph" w:styleId="Heading{lvl}">'
            f'<w:name w:val="Heading {lvl}"/><w:basedOn w:val="Normal"/>'
            f"<w:pPr><w:outlineLvl w:val=\"{lvl - 1}\"/></w:pPr>"
            f"<w:rPr><w:b/><w:sz w:val=\"{sizes[lvl]}\"/></w:rPr>"
            f"</w:style>"
        )
    styles.append("</w:styles>")
    return "".join(styles)


def _numbering_xml(has_unordered: bool, has_ordered: bool) -> str:
    parts = [
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>",
        f"<w:numbering xmlns:w=\"{W_NS}\">",
    ]
    if has_unordered:
        parts.append(
            '<w:abstractNum w:abstractNumId="0">'
            '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="&#x2022;"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>'
            '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="o"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="1440" w:hanging="360"/></w:pPr></w:lvl>'
            "</w:abstractNum>"
        )
    if has_ordered:
        parts.append(
            '<w:abstractNum w:abstractNumId="1">'
            '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>'
            '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%2."/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="1440" w:hanging="360"/></w:pPr></w:lvl>'
            "</w:abstractNum>"
        )
    if has_unordered:
        parts.append('<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>')
    if has_ordered:
        parts.append('<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>')
    parts.append("</w:numbering>")
    return "".join(parts)


_IMAGE_EXT_BY_MIME = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}


def _image_ext_for(name: str | None, mime: str | None) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if name and "." in name else ""
    if ext not in {"png", "jpg", "jpeg", "gif", "webp"}:
        ext = _IMAGE_EXT_BY_MIME.get((mime or "").lower(), "png")
    return ext


def write_docx(document: Document) -> bytes:
    # Collect images (block-level and inline image runs).
    image_targets: list[tuple[str, str]] = []
    image_rids: dict[int, str] = {}
    run_image_rids: dict[int, str] = {}
    image_exts: set[str] = set()
    media_files: list[tuple[str, bytes]] = []
    next_rid = 3  # rId1 styles, rId2 numbering
    img_index = 1

    def register_image(name: str | None, mime: str | None, data: bytes) -> str:
        nonlocal next_rid, img_index
        ext = _image_ext_for(name, mime)
        if not name or not name.lower().endswith("." + ext):
            name = f"image{img_index}.{ext}"
        target = f"media/image{img_index}.{ext}"
        rid = f"rId{next_rid}"
        next_rid += 1
        img_index += 1
        image_targets.append((rid, target))
        image_exts.add(ext)
        media_files.append((f"word/{target}", data))
        return rid

    for idx, block in enumerate(document.blocks):
        if block.kind == "image" and block.image_data:
            image_rids[idx] = register_image(
                block.image_name, getattr(block, "image_mime", None), block.image_data
            )

    def collect_run_images(runs: list[TextRun]) -> None:
        for run in runs:
            if run.image_data and id(run) not in run_image_rids:
                run_image_rids[id(run)] = register_image(
                    run.image_name, run.image_mime, run.image_data
                )

    for block in document.blocks:
        collect_run_images(block.runs)
        for row in block.rows:
            for cell in row.cells:
                collect_run_images(cell.runs)

    image_ctx = {"run_rids": run_image_rids, "next_id": 1}
    doc_xml, has_unordered, has_ordered = _document_xml(document, image_rids, image_ctx)
    has_numbering = has_unordered or has_ordered

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _content_types_xml(has_numbering, image_exts))
        zf.writestr("_rels/.rels", _rels_xml())
        zf.writestr("word/document.xml", doc_xml)
        zf.writestr("word/styles.xml", _styles_xml())
        zf.writestr("word/_rels/document.xml.rels", _document_rels_xml(has_numbering, image_targets))
        if has_numbering:
            zf.writestr("word/numbering.xml", _numbering_xml(has_unordered, has_ordered))
        for path, data in media_files:
            zf.writestr(path, data)
    return buf.getvalue()
