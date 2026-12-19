from __future__ import annotations

import re

from html.parser import HTMLParser

from uce.model import Block, Document, TableCell, TableRow, TextRun
from uce.util import decode_text

_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "br"}
_SKIP_TAGS = {"script", "style", "head"}

_CSS_COLOR_HEX = {
    "black": "000000",
    "white": "FFFFFF",
    "red": "FF0000",
    "green": "008000",
    "lime": "00FF00",
    "blue": "0000FF",
    "yellow": "FFFF00",
    "orange": "FFA500",
    "purple": "800080",
    "magenta": "FF00FF",
    "cyan": "00FFFF",
    "gray": "808080",
    "grey": "808080",
}


def _color_to_hex(value: str | None) -> str | None:
    """Convert a CSS color (name, #hex, rgb(...)) to a DOCX color value."""
    if not value:
        return None
    v = value.strip()
    low = v.lower()
    if low in _CSS_COLOR_HEX:
        return _CSS_COLOR_HEX[low]
    if low.startswith("#"):
        h = low.lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) >= 6:
            return h[:6].upper()
        return None
    m = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", low)
    if m:
        return "".join(f"{min(255, max(0, int(c))):02X}" for c in m.groups())
    return None


def _parse_line_height(value: str) -> tuple[str, float] | None:
    """Parse a CSS line-height value.

    Returns ("multiple", n) for unitless values (n is a multiplier of the
    font size) or ("leading", points) for px/pt values.
    """
    v = value.strip().lower()
    if v.endswith("px"):
        return ("leading", float(v[:-2]) * 0.75)
    if v.endswith("pt"):
        return ("leading", float(v[:-2]))
    if re.match(r"^-?\d+(\.\d+)?$", v):
        return ("multiple", float(v))
    return None


def _parse_decls(style: str) -> dict[str, str]:
    decls: dict[str, str] = {}
    for part in style.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            decls[k.strip().lower()] = v.strip()
    return decls


class _HTMLDocParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self._block_kind: str | None = None
        self._block_level: int = 1
        self._list_type: str | None = None
        self._list_stack: list[str] = []
        self._runs: list[TextRun] = []
        self._bold_depth = 0
        self._italic_depth = 0
        self._skip_depth = 0
        self._pending_text: list[str] = []
        # Current inline formatting (color, alignment, line height).
        self._current_color: str | None = None
        self._current_align: str | None = None
        self._line_spacing_kind: str | None = None
        self._line_spacing_value: float | None = None
        # Table state.
        self._in_table = False
        self._table_rows: list[TableRow] = []
        self._cur_row: TableRow | None = None
        self._cur_cell: TableCell | None = None

    def _flush_text(self) -> None:
        if not self._pending_text:
            return
        text = "".join(self._pending_text)
        self._pending_text = []
        if not text:
            return
        run = TextRun(
            text=text,
            bold=self._bold_depth > 0,
            italic=self._italic_depth > 0,
            color=self._current_color,
        )
        if self._runs and self._runs[-1].bold == run.bold and self._runs[-1].italic == run.italic and self._runs[-1].color == run.color:
            self._runs[-1].text += run.text
        else:
            self._runs.append(run)

    def _add_cell_text(self, text: str) -> None:
        if not text:
            return
        run = TextRun(
            text=text,
            bold=self._bold_depth > 0,
            italic=self._italic_depth > 0,
            color=self._current_color,
        )
        if self._cur_cell is not None and self._cur_cell.runs and self._cur_cell.runs[-1].bold == run.bold and self._cur_cell.runs[-1].italic == run.italic and self._cur_cell.runs[-1].color == run.color:
            self._cur_cell.runs[-1].text += run.text
        elif self._cur_cell is not None:
            self._cur_cell.runs.append(run)

    def _start_block(self, kind: str, level: int = 1, list_type: str | None = None) -> None:
        # If we were already in a block, close it first.
        if self._block_kind is not None:
            self._end_block()
        self._block_kind = kind
        self._block_level = level
        self._list_type = list_type
        self._runs = []
        self._pending_text = []

    def _end_block(self) -> None:
        self._flush_text()
        if self._block_kind is None:
            return
        # Normalize whitespace inside blocks.
        runs = _normalize_runs(self._runs)
        # Skip completely empty paragraphs produced by layout tags, but keep empty
        # paragraphs if they were explicit <p> blocks.
        if runs or self._block_kind in {"paragraph", "heading", "list_item"}:
            alignment = self._current_align if self._current_align in ("left", "center", "right") else None
            block = Block(
                kind=self._block_kind,  # type: ignore[arg-type]
                runs=runs if runs else [TextRun(text="")],
                level=self._block_level,
                list_type=self._list_type,  # type: ignore[arg-type]
                alignment=alignment,
            )
            if self._line_spacing_kind == "multiple" and self._line_spacing_value is not None:
                block.line_spacing = self._line_spacing_value
            elif self._line_spacing_kind == "leading" and self._line_spacing_value is not None:
                block.leading = self._line_spacing_value
            self.blocks.append(block)
        self._block_kind = None
        self._block_level = 1
        self._list_type = None
        self._runs = []
        self._pending_text = []

    # ------------------------------------------------------------------
    # Tag handlers
    # ------------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return

        # Extract style/color attributes from any tag.
        for name, value in attrs:
            if name == "style" and value:
                decls = _parse_decls(value)
                if "color" in decls:
                    self._current_color = _color_to_hex(decls["color"])
                if "text-align" in decls:
                    self._current_align = decls["text-align"].strip().lower()
                if "line-height" in decls:
                    lh = _parse_line_height(decls["line-height"])
                    if lh is not None:
                        self._line_spacing_kind, self._line_spacing_value = lh
            elif name == "color" and value:
                self._current_color = _color_to_hex(value)

        if tag in {"b", "strong"}:
            self._flush_text()
            self._bold_depth += 1
            return
        if tag in {"i", "em"}:
            self._flush_text()
            self._italic_depth += 1
            return
        if tag == "ul":
            self._list_stack.append("unordered")
            return
        if tag == "ol":
            self._list_stack.append("ordered")
            return
        if tag == "li":
            list_type = self._list_stack[-1] if self._list_stack else "unordered"
            self._start_block("list_item", level=1, list_type=list_type)
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._start_block("heading", level=int(tag[1]))
            return
        if tag in {"p", "div"}:
            self._start_block("paragraph")
            return
        if tag == "br":
            if self._block_kind is None:
                # A bare <br> creates a paragraph break.
                self._start_block("paragraph")
                self._end_block()
            else:
                self._pending_text.append("\n")
            return
        if tag == "table":
            if self._block_kind is not None:
                self._end_block()
            self._in_table = True
            self._table_rows = []
            self._cur_row = None
            self._cur_cell = None
            return
        if self._in_table:
            if tag == "tr":
                row = TableRow()
                self._table_rows.append(row)
                self._cur_row = row
                return
            if tag in {"td", "th"}:
                cell = TableCell()
                if self._cur_row is not None:
                    self._cur_row.cells.append(cell)
                else:
                    row = TableRow()
                    row.cells.append(cell)
                    self._table_rows.append(row)
                self._cur_cell = cell
                return
            # Other tags inside table cells: track bold/italic only.
            if tag in {"b", "strong"}:
                self._flush_text()
                self._bold_depth += 1
                return
            if tag in {"i", "em"}:
                self._flush_text()
                self._italic_depth += 1
                return
            return

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return

        if tag in {"b", "strong"}:
            self._flush_text()
            self._bold_depth = max(0, self._bold_depth - 1)
            return
        if tag in {"i", "em"}:
            self._flush_text()
            self._italic_depth = max(0, self._italic_depth - 1)
            return
        if tag in {"ul", "ol"}:
            if self._list_stack:
                self._list_stack.pop()
            return
        if tag in {"li", "p", "div", "h1", "h2", "h3", "h4", "h5", "h6"}:
            if self._block_kind is not None:
                self._end_block()
            return
        if tag in {"td", "th"}:
            # Cell content is finalized as runs are added.
            self._cur_cell = None
            return
        if tag == "table":
            if self._in_table:
                if self._cur_cell is not None:
                    self._cur_cell = None
                if self._table_rows or any(c.runs for r in self._table_rows for c in r.cells):
                    self.blocks.append(Block(kind="table", rows=self._table_rows))
                self._in_table = False
                self._table_rows = []
                self._cur_row = None
            return

    def handle_data(self, data: str) -> None:
        if self._skip_depth or not data:
            return
        if self._in_table:
            if self._cur_cell is not None and data:
                self._add_cell_text(data)
            return
        if self._block_kind is None:
            # Text outside explicit blocks becomes a paragraph.
            if data.strip():
                self._start_block("paragraph")
            else:
                return
        self._pending_text.append(data)

    def close(self) -> None:
        super().close()
        if self._block_kind is not None:
            self._end_block()


def _normalize_runs(runs: list[TextRun]) -> list[TextRun]:
    # Collapse whitespace but preserve intentional newlines from <br>.
    normalized: list[TextRun] = []
    for run in runs:
        text = run.text.replace("\r\n", "\n").replace("\r", "\n")
        # Collapse spaces/tabs around newlines.
        parts = text.split("\n")
        cleaned_parts: list[str] = []
        for i, part in enumerate(parts):
            collapsed = " ".join(part.split())
            cleaned_parts.append(collapsed)
        text = "\n".join(cleaned_parts)
        if not text:
            continue
        if normalized and normalized[-1].bold == run.bold and normalized[-1].italic == run.italic and normalized[-1].color == run.color and normalized[-1].font_size == run.font_size:
            # Avoid double spaces at join boundaries.
            sep = ""
            if normalized[-1].text and text and not normalized[-1].text.endswith((" ", "\n")) and not text.startswith((" ", "\n")):
                sep = " "
            normalized[-1].text += sep + text
        else:
            normalized.append(TextRun(text=text, bold=run.bold, italic=run.italic, color=run.color, font_size=run.font_size))
    # Trim edges.
    if normalized:
        normalized[0].text = normalized[0].text.lstrip()
        normalized[-1].text = normalized[-1].text.rstrip()
    return [r for r in normalized if r.text]


def parse_html(content: bytes | str) -> Document:
    text = decode_text(content) if isinstance(content, bytes) else content
    parser = _HTMLDocParser()
    parser.feed(text)
    parser.close()
    blocks = parser.blocks
    if not blocks:
        blocks = [Block(kind="paragraph", runs=[TextRun(text="")])]
    return Document(blocks=blocks)
