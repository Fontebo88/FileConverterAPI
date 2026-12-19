from __future__ import annotations

from uce.model import Document, TextRun


def _escape_md_text(text: str) -> str:
    # Minimal escaping for text content. We avoid over-escaping to keep output readable.
    return (
        text.replace("\\", "\\\\")
        .replace("*", "\\*")
        .replace("_", "\\_")
        .replace("`", "\\`")
    )


def _render_run(run: TextRun) -> str:
    text = run.text
    if not text:
        return ""
    if not run.bold and not run.italic:
        return _escape_md_text(text)

    # Preserve leading/trailing whitespace outside markers.
    leading = len(text) - len(text.lstrip(" "))
    trailing = len(text) - len(text.rstrip(" "))
    if leading == len(text):
        return text  # all spaces
    core = text[leading : len(text) - trailing if trailing else None]
    core = _escape_md_text(core)
    if run.bold and run.italic:
        core = f"***{core}***"
    elif run.bold:
        core = f"**{core}**"
    elif run.italic:
        core = f"*{core}*"
    return (" " * leading) + core + (" " * trailing)


def _render_runs(runs: list[TextRun]) -> str:
    return "".join(_render_run(run) for run in runs)


def _render_table(block) -> list[str]:
    rows = block.rows
    if not rows:
        return []
    rendered_rows: list[list[str]] = []
    for row in rows:
        rendered_rows.append([" ".join(_render_runs(cell.runs).splitlines()).strip() for cell in row.cells])
    col_count = max((len(r) for r in rendered_rows), default=0)
    norm = [r + [""] * (col_count - len(r)) for r in rendered_rows]
    out_lines = ["| " + " | ".join(norm[0]) + " |"]
    out_lines.append("| " + " | ".join(["---"] * col_count) + " |")
    for row in norm[1:]:
        out_lines.append("| " + " | ".join(row) + " |")
    if len(norm) == 1:
        # Single-row table: keep header + separator only (valid markdown table).
        pass
    return out_lines


def write_md(document: Document) -> bytes:
    out: list[str] = []
    ordered_counters: dict[int, int] = {}

    for i, block in enumerate(document.blocks):
        block_lines: list[str] = []
        if block.kind == "table":
            block_lines = _render_table(block)
            ordered_counters.clear()
        elif block.kind == "image":
            label = (block.image_name or "image").replace("]", "")
            block_lines = [f"![{label}]({label})"]
            ordered_counters.clear()
        else:
            content = _render_runs(block.runs)
            if block.kind == "heading":
                level = min(max(block.level, 1), 6)
                block_lines = [f"{'#' * level} {content}".rstrip()]
                ordered_counters.clear()
            elif block.kind == "list_item":
                if block.list_type == "ordered":
                    n = ordered_counters.get(block.level, 0) + 1
                    ordered_counters[block.level] = n
                    block_lines = [f"{n}. {content}".rstrip()]
                else:
                    ordered_counters.clear()
                    block_lines = [f"- {content}".rstrip()]
            else:
                ordered_counters.clear()
                block_lines = [content]

        for line in block_lines:
            out.append(line)

        # Spacing: blank line between blocks, except consecutive list items of same type.
        if i < len(document.blocks) - 1:
            nxt = document.blocks[i + 1]
            if block.kind == "list_item" and nxt.kind == "list_item" and block.list_type == nxt.list_type:
                continue
            out.append("")

    return ("\n".join(out)).encode("utf-8")
