from __future__ import annotations

import base64
from html import escape

from uce.model import Document, TextRun


def _render_runs(runs: list[TextRun]) -> str:
    parts: list[str] = []
    for run in runs:
        text = escape(run.text).replace("\n", "<br>")
        if not text:
            continue
        if run.bold:
            text = f"<strong>{text}</strong>"
        if run.italic:
            text = f"<em>{text}</em>"
        parts.append(text)
    return "".join(parts)


def _render_table(block) -> list[str]:
    lines = ["  <table border=\"1\" cellpadding=\"4\" cellspacing=\"0\">"]
    for ri, row in enumerate(block.rows):
        lines.append("    <tr>")
        tag = "th" if ri == 0 else "td"
        for cell in row.cells:
            lines.append(f"      <{tag}>{_render_runs(cell.runs)}</{tag}>")
        lines.append("    </tr>")
    lines.append("  </table>")
    return lines


def write_html(document: Document) -> bytes:
    lines: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '  <meta charset="utf-8">',
        "  <title>Converted Document</title>",
        "</head>",
        "<body>",
    ]

    open_list: str | None = None  # "ul" or "ol"

    def close_list() -> None:
        nonlocal open_list
        if open_list:
            lines.append(f"</{open_list}>")
            open_list = None

    for block in document.blocks:
        if block.kind == "table":
            close_list()
            lines.extend(_render_table(block))
            continue
        if block.kind == "image":
            close_list()
            name = escape(block.image_name or "image")
            if block.image_data:
                mime = block.image_mime or "application/octet-stream"
                b64 = base64.b64encode(block.image_data).decode("ascii")
                src = f"data:{mime};base64,{b64}"
            else:
                src = name
            lines.append(f'  <p><img src="{src}" alt="{name}"></p>')
            continue

        content = _render_runs(block.runs)
        if block.kind == "heading":
            close_list()
            level = min(max(block.level, 1), 6)
            lines.append(f"  <h{level}>{content}</h{level}>")
        elif block.kind == "list_item":
            list_tag = "ol" if block.list_type == "ordered" else "ul"
            if open_list != list_tag:
                close_list()
                lines.append(f"  <{list_tag}>")
                open_list = list_tag
            lines.append(f"    <li>{content}</li>")
        else:
            close_list()
            lines.append(f"  <p>{content}</p>")

    close_list()
    lines.extend(["</body>", "</html>"])
    return ("\n".join(lines) + "\n").encode("utf-8")
