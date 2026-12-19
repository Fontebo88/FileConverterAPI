from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

BlockKind = Literal["paragraph", "heading", "list_item", "table", "image"]


@dataclass
class TextRun:
    """A contiguous run of text with inline styling."""

    text: str
    bold: bool = False
    italic: bool = False
    font_size: float | None = None  # in points (None = inherit)
    color: str | None = None  # DOCX color value (hex without '#', e.g. "FF0000")
    # Optional inline image (when set, text is usually empty).
    image_name: str | None = None
    image_data: bytes | None = None
    image_mime: str | None = None
    image_width: float | None = None  # display width in points
    image_height: float | None = None  # display height in points


@dataclass
class TableCell:
    """A table cell containing block-like text runs."""

    runs: list[TextRun] = field(default_factory=list)
    shading: str | None = None  # background fill (DOCX color value, hex without '#')
    alignment: str | None = None  # horizontal: "left", "center", or "right"
    vertical_alignment: str | None = None  # vertical: "top", "center", or "bottom"

    def text(self) -> str:
        return "".join(run.text for run in self.runs)


@dataclass
class TableRow:
    cells: list[TableCell] = field(default_factory=list)
    height: float | None = None  # minimum row height in points


@dataclass
class Block:
    """A structural document block.

    kind:
        - "paragraph": a normal paragraph.
        - "heading": a heading; `level` is 1-6.
        - "list_item": a list item; `list_type` is "unordered" or "ordered".
        - "table": tabular data in `rows`.
        - "image": an embedded image placeholder/reference (`image_name`, `image_data`, `image_mime`).
    """

    kind: BlockKind
    runs: list[TextRun] = field(default_factory=list)
    level: int = 1
    list_type: Literal["unordered", "ordered"] | None = None
    rows: list[TableRow] = field(default_factory=list)
    image_name: str | None = None
    image_data: bytes | None = None
    image_mime: str | None = None
    image_width: float | None = None  # display width in points
    image_height: float | None = None  # display height in points
    alignment: str | None = None  # "left", "center", or "right"
    # Line spacing (paragraph properties).
    line_spacing: float | None = None  # multiples of 12pt (python-docx semantics)
    leading: float | None = None  # absolute line spacing in points (w:lineRule="exact")
    spacing_before: float | None = None  # in points
    spacing_after: float | None = None  # in points
    # Optional table column widths (source units, e.g. points for PDF tables).
    column_widths: list[float] | None = None

    def text(self) -> str:
        if self.kind == "table":
            return "\n".join("\t".join(cell.text() for cell in row.cells) for row in self.rows)
        return "".join(run.text for run in self.runs)


@dataclass
class Document:
    """Intermediate representation for a document."""

    blocks: list[Block] = field(default_factory=list)
    title: str | None = None

    def plain_text(self) -> str:
        lines: list[str] = []
        for block in self.blocks:
            if block.kind == "table":
                for row in block.rows:
                    lines.append("\t".join(cell.text() for cell in row.cells))
                continue
            if block.kind == "image":
                label = block.image_name or "image"
                lines.append(f"[Image: {label}]")
                continue
            prefix = ""
            if block.kind == "list_item":
                prefix = "- " if block.list_type != "ordered" else "1. "
            lines.append(prefix + block.text())
        return "\n".join(lines)
