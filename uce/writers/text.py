from __future__ import annotations

from uce.model import Document


def write_txt(document: Document) -> bytes:
    lines: list[str] = []
    ordered_counters: dict[int, int] = {}

    for block in document.blocks:
        if block.kind == "table":
            for row in block.rows:
                lines.append("\t".join(cell.text() for cell in row.cells))
            ordered_counters.clear()
            continue
        if block.kind == "image":
            label = block.image_name or "image"
            lines.append(f"[Image: {label}]")
            ordered_counters.clear()
            continue

        text = "".join(run.text for run in block.runs)
        if block.kind == "heading":
            lines.append(text)
            ordered_counters.clear()
        elif block.kind == "list_item":
            if block.list_type == "ordered":
                n = ordered_counters.get(block.level, 0) + 1
                ordered_counters[block.level] = n
                lines.append(f"{n}. {text}")
            else:
                ordered_counters.clear()
                lines.append(f"- {text}")
        else:
            ordered_counters.clear()
            lines.append(text)

    return ("\n".join(lines)).encode("utf-8")
