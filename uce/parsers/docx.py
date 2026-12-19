from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree as ET

from uce.model import Block, Document, TableCell, TableRow, TextRun

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
NS = {"w": W_NS, "r": R_NS, "a": A_NS, "wp": WP_NS, "pic": PIC_NS}


def _w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def _r(tag: str) -> str:
    return f"{{{R_NS}}}{tag}"


def _a(tag: str) -> str:
    return f"{{{A_NS}}}{tag}"


def _read_xml(zf: zipfile.ZipFile, name: str) -> ET.Element | None:
    try:
        with zf.open(name) as f:
            return ET.fromstring(f.read())
    except KeyError:
        return None
    except ET.ParseError as exc:
        raise ValueError(f"Invalid DOCX XML part: {name}") from exc


def _relationships(zf: zipfile.ZipFile, rels_path: str) -> dict[str, str]:
    root = _read_xml(zf, rels_path)
    if root is None:
        return {}
    rels: dict[str, str] = {}
    for rel in root.findall(".//{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"):
        rid = rel.get("Id")
        target = rel.get("Target")
        if rid and target:
            rels[rid] = target
    return rels


def _num_formats(zf: zipfile.ZipFile) -> dict[str, dict[int, str]]:
    """Map numId -> {ilvl: format} using numbering.xml."""
    root = _read_xml(zf, "word/numbering.xml")
    if root is None:
        return {}

    abstract: dict[str, dict[int, str]] = {}
    for abs_num in root.findall("w:abstractNum", NS):
        abs_id = abs_num.get(_w("abstractNumId"))
        if abs_id is None:
            continue
        levels: dict[int, str] = {}
        for lvl in abs_num.findall("w:lvl", NS):
            ilvl_raw = lvl.get(_w("ilvl"), "0")
            try:
                ilvl = int(ilvl_raw)
            except ValueError:
                ilvl = 0
            num_fmt = lvl.find("w:numFmt", NS)
            fmt = "ordered"
            if num_fmt is not None and num_fmt.get(_w("val")) == "bullet":
                fmt = "unordered"
            levels[ilvl] = fmt
        abstract[abs_id] = levels

    mapping: dict[str, dict[int, str]] = {}
    for num in root.findall("w:num", NS):
        num_id = num.get(_w("numId"))
        if num_id is None:
            continue
        abs_ref = num.find("w:abstractNumId", NS)
        if abs_ref is None:
            continue
        abs_id = abs_ref.get(_w("val"))
        if abs_id and abs_id in abstract:
            mapping[num_id] = dict(abstract[abs_id])
    return mapping


def _paragraph_style(paragraph: ET.Element) -> str | None:
    ppr = paragraph.find("w:pPr", NS)
    if ppr is None:
        return None
    style = ppr.find("w:pStyle", NS)
    if style is None:
        return None
    return style.get(_w("val"))


def _heading_level(style: str | None) -> int | None:
    if not style:
        return None
    s = style.lower().replace(" ", "")
    if s in {"title", "subtitle"}:
        return 1 if s == "title" else 2
    if s.startswith("heading"):
        rest = s[len("heading") :]
        if rest.isdigit():
            level = int(rest)
            if 1 <= level <= 6:
                return level
    return None


def _is_on(prop: ET.Element | None) -> bool:
    if prop is None:
        return False
    val = prop.get(_w("val"))
    return val is None or val.lower() not in {"0", "false", "off"}


def _append_run(
    runs: list[TextRun],
    text: str,
    bold: bool,
    italic: bool,
    color: str | None = None,
    font_size: float | None = None,
) -> None:
    if not text:
        return
    if runs and runs[-1].bold == bold and runs[-1].italic == italic and runs[-1].color == color and runs[-1].font_size == font_size:
        runs[-1].text += text
    else:
        runs.append(TextRun(text=text, bold=bold, italic=italic, color=color, font_size=font_size))


def _parse_run_element(run: ET.Element, runs: list[TextRun]) -> None:
    rpr = run.find("w:rPr", NS)
    bold = _is_on(rpr.find("w:b", NS)) if rpr is not None else False
    italic = _is_on(rpr.find("w:i", NS)) if rpr is not None else False
    color = None
    font_size = None
    if rpr is not None:
        color_el = rpr.find("w:color", NS)
        if color_el is not None:
            color = color_el.get(_w("val"))
        sz_el = rpr.find("w:sz", NS)
        if sz_el is not None:
            try:
                font_size = int(sz_el.get(_w("val"))) / 2.0
            except (TypeError, ValueError):
                pass

    for node in run:
        tag = node.tag
        if tag == _w("t"):
            _append_run(runs, node.text or "", bold, italic, color=color, font_size=font_size)
        elif tag == _w("tab"):
            _append_run(runs, "\t", bold, italic, color=color, font_size=font_size)
        elif tag == _w("br") or tag == _w("cr"):
            _append_run(runs, "\n", bold, italic, color=color, font_size=font_size)


def _paragraph_runs(paragraph: ET.Element) -> list[TextRun]:
    runs: list[TextRun] = []
    for child in paragraph:
        if child.tag == _w("r"):
            _parse_run_element(child, runs)
        elif child.tag == _w("hyperlink"):
            for run in child.findall("w:r", NS):
                _parse_run_element(run, runs)
        elif child.tag == _w("smartTag"):
            for run in child.findall(".//w:r", NS):
                _parse_run_element(run, runs)
    if not runs:
        runs = [TextRun(text="")]
    return runs


def _image_blocks_from_paragraph(paragraph: ET.Element, zf: zipfile.ZipFile, rels: dict[str, str]) -> list[Block]:
    blocks: list[Block] = []
    drawings = paragraph.findall(".//wp:inline", NS) + paragraph.findall(".//wp:anchor", NS)
    if not drawings:
        drawings = [paragraph]
    for drawing in drawings:
        width = height = None
        if drawing is not paragraph:
            extent = drawing.find("wp:extent", NS)
            if extent is not None:
                try:
                    cx = int(extent.get("cx"))
                    cy = int(extent.get("cy"))
                    if cx > 0 and cy > 0:
                        width = cx / 12700.0
                        height = cy / 12700.0
                except (TypeError, ValueError):
                    width = height = None
        for blip in drawing.findall(".//a:blip", NS):
            embed = blip.get(_r("embed"))
            if not embed:
                continue
            target = rels.get(embed)
            if not target:
                continue
            # Resolve target path relative to word/ directory.
            if not target.startswith("/"):
                part_name = "word/" + target.lstrip("./")
            else:
                part_name = target.lstrip("/")
            try:
                with zf.open(part_name) as f:
                    data = f.read()
            except KeyError:
                continue
            name = part_name.split("/")[-1]
            ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
            mime = {
                "png": "image/png",
                "jpg": "image/jpeg",
                "jpeg": "image/jpeg",
                "gif": "image/gif",
                "bmp": "image/bmp",
                "webp": "image/webp",
            }.get(ext, "application/octet-stream")
            blocks.append(
                Block(
                    kind="image",
                    image_name=name,
                    image_data=data,
                    image_mime=mime,
                    image_width=width,
                    image_height=height,
                )
            )
    return blocks


def _paragraph_formatting(ppr: ET.Element | None):
    """Extract alignment and spacing from a w:pPr element.

    Returns (alignment, line_spacing, leading, spacing_before, spacing_after).
    `line_spacing` is a multiple of 12pt; `leading` is an absolute line
    height in points (w:lineRule="exact").
    """
    if ppr is None:
        return None, None, None, None, None
    alignment = None
    jc = ppr.find("w:jc", NS)
    if jc is not None:
        val = jc.get(_w("val"))
        if val in ("left", "center", "right"):
            alignment = val
    spacing = ppr.find("w:spacing", NS)
    if spacing is None:
        return alignment, None, None, None, None
    line_spacing = None
    leading = None
    spacing_before = None
    spacing_after = None
    # w:line, w:lineRule, w:before, w:after are attributes of w:spacing.
    line_val = _int_attr(spacing, "line")
    if line_val is not None:
        rule = _str_attr(spacing, "lineRule")
        if rule == "exact":
            leading = line_val / 20.0
        else:
            line_spacing = line_val / 240.0
    before_val = _int_attr(spacing, "before")
    if before_val is not None:
        spacing_before = before_val / 20.0
    after_val = _int_attr(spacing, "after")
    if after_val is not None:
        spacing_after = after_val / 20.0
    return alignment, line_spacing, leading, spacing_before, spacing_after


def _int_attr(el: ET.Element, name: str) -> int | None:
    raw = el.get(_w(name))
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _str_attr(el: ET.Element, name: str) -> str | None:
    return el.get(_w(name))


def _parse_paragraph(paragraph: ET.Element, num_map: dict[str, dict[int, str]]) -> Block:
    ppr = paragraph.find("w:pPr", NS)
    style = _paragraph_style(paragraph)
    heading = _heading_level(style)

    alignment, line_spacing, leading, spacing_before, spacing_after = _paragraph_formatting(ppr)

    list_type = None
    list_level = 1
    if ppr is not None:
        num_pr = ppr.find("w:numPr", NS)
        if num_pr is not None:
            num_id_el = num_pr.find("w:numId", NS)
            num_id = num_id_el.get(_w("val")) if num_id_el is not None else None
            ilvl_el = num_pr.find("w:ilvl", NS)
            ilvl_raw = ilvl_el.get(_w("val")) if ilvl_el is not None else "0"
            try:
                ilvl = int(ilvl_raw)
            except ValueError:
                ilvl = 0
            if num_id and num_id != "0":
                levels = num_map.get(num_id, {})
                list_type = levels.get(ilvl, levels.get(0, "unordered"))
                list_level = max(1, ilvl + 1)

    runs = _paragraph_runs(paragraph)

    if heading is not None:
        return Block(kind="heading", level=heading, runs=runs, alignment=alignment, line_spacing=line_spacing, leading=leading, spacing_before=spacing_before, spacing_after=spacing_after)
    if list_type is not None:
        return Block(kind="list_item", level=list_level, list_type=list_type, runs=runs, alignment=alignment, line_spacing=line_spacing, leading=leading, spacing_before=spacing_before, spacing_after=spacing_after)
    return Block(kind="paragraph", runs=runs, alignment=alignment, line_spacing=line_spacing, leading=leading, spacing_before=spacing_before, spacing_after=spacing_after)


def _parse_table(table: ET.Element, num_map: dict[str, dict[int, str]]) -> Block:
    rows: list[TableRow] = []
    column_widths: list[float] | None = None
    table_alignment: str | None = None
    tbl_pr = table.find("w:tblPr", NS)
    if tbl_pr is not None:
        jc = tbl_pr.find("w:jc", NS)
        if jc is not None:
            val = jc.get(_w("val"))
            if val in ("center", "right"):
                table_alignment = val
            elif val == "left":
                table_alignment = "left"
            elif val == "end":
                table_alignment = "right"
    grid = table.find("w:tblGrid", NS)
    if grid is not None:
        widths: list[float] = []
        for gc in grid.findall("w:gridCol", NS):
            try:
                w = int(gc.get(_w("w"))) / 20.0
            except (TypeError, ValueError):
                widths = []
                break
            if w <= 0:
                widths = []
                break
            widths.append(w)
        if widths:
            column_widths = widths
    for row in table.findall("w:tr", NS):
        row_height: float | None = None
        tr_pr = row.find("w:trPr", NS)
        if tr_pr is not None:
            tr_h = tr_pr.find("w:trHeight", NS)
            if tr_h is not None:
                try:
                    val = int(tr_h.get(_w("val")))
                    if val > 0:
                        row_height = val / 20.0
                except (TypeError, ValueError):
                    pass
        cells: list[TableCell] = []
        for cell in row.findall("w:tc", NS):
            shading = None
            v_align = None
            tc_pr = cell.find("w:tcPr", NS)
            if tc_pr is not None:
                shd = tc_pr.find("w:shd", NS)
                if shd is not None:
                    fill = (shd.get(_w("fill")) or "").strip()
                    if len(fill) == 6 and all(c in "0123456789abcdefABCDEF" for c in fill):
                        shading = fill.upper()
                valign_el = tc_pr.find("w:vAlign", NS)
                if valign_el is not None:
                    vv = valign_el.get(_w("val"))
                    if vv in ("top", "center", "bottom"):
                        v_align = vv
            cell_runs: list[TextRun] = []
            cell_alignment: str | None = None
            paragraphs = cell.findall("w:p", NS)
            for pi, para in enumerate(paragraphs):
                block = _parse_paragraph(para, num_map)
                if cell_alignment is None and block.alignment in ("left", "center", "right"):
                    cell_alignment = block.alignment
                if pi > 0 and (cell_runs or block.runs):
                    # Separate paragraphs inside a cell with a newline.
                    if cell_runs and cell_runs[-1].text:
                        cell_runs[-1].text += "\n"
                    elif not cell_runs:
                        cell_runs.append(TextRun(text="\n"))
                for run in block.runs:
                    if cell_runs and cell_runs[-1].bold == run.bold and cell_runs[-1].italic == run.italic and cell_runs[-1].color == run.color and cell_runs[-1].font_size == run.font_size:
                        cell_runs[-1].text += run.text
                    else:
                        cell_runs.append(TextRun(text=run.text, bold=run.bold, italic=run.italic, color=run.color, font_size=run.font_size))
            if not cell_runs:
                cell_runs = [TextRun(text="")]
            cells.append(
                TableCell(
                    runs=cell_runs,
                    shading=shading,
                    alignment=cell_alignment,
                    vertical_alignment=v_align,
                )
            )
        rows.append(TableRow(cells=cells, height=row_height))
    return Block(kind="table", rows=rows, alignment=table_alignment, column_widths=column_widths)


def parse_docx(content: bytes | str) -> Document:
    if isinstance(content, str):
        raise ValueError("DOCX content must be bytes")

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            doc_root = _read_xml(zf, "word/document.xml")
            if doc_root is None:
                raise ValueError("Invalid DOCX: missing word/document.xml")
            num_map = _num_formats(zf)
            rels = _relationships(zf, "word/_rels/document.xml.rels")

            body = doc_root.find("w:body", NS)
            if body is None:
                raise ValueError("Invalid DOCX: missing document body")

            blocks: list[Block] = []
            for child in body:
                if child.tag == _w("p"):
                    blocks.append(_parse_paragraph(child, num_map))
                    blocks.extend(_image_blocks_from_paragraph(child, zf, rels))
                elif child.tag == _w("tbl"):
                    blocks.append(_parse_table(child, num_map))

            if not blocks:
                blocks = [Block(kind="paragraph", runs=[TextRun(text="")])]
            return Document(blocks=blocks)
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid DOCX: not a valid ZIP package") from exc
