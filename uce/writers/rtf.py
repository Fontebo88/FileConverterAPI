from __future__ import annotations

from uce.model import Document, TextRun


def _rtf_escape(text: str) -> str:
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append(r"\\")
        elif ch == "{":
            out.append(r"\{")
        elif ch == "}":
            out.append(r"\}")
        elif ch == "\n":
            out.append(r"\line ")
        elif ch == "\t":
            out.append(r"\tab ")
        elif ch == "\u00A0":
            out.append(r"\~")
        else:
            code = ord(ch)
            if code < 128:
                out.append(ch)
            elif code <= 0xFF:
                # Use hex escape in cp1252 range where possible; fallback to unicode.
                out.append(f"\\'{code:02x}")
            else:
                # RTF unicode escape: \uN? where N is signed 16-bit, followed by fallback char.
                signed = code if code < 32768 else code - 65536
                out.append(f"\\u{signed}?")
    return "".join(out)


def _render_runs(runs: list[TextRun]) -> str:
    parts: list[str] = []
    for run in runs:
        text = _rtf_escape(run.text)
        if not text:
            continue
        prefix = ""
        suffix = ""
        if run.bold:
            prefix += r"\b "
            suffix = r"\b0 " + suffix
        if run.italic:
            prefix += r"\i "
            suffix = r"\i0 " + suffix
        parts.append(prefix + text + suffix)
    return "".join(parts)


def write_rtf(document: Document) -> bytes:
    # Minimal RTF header with a default font.
    lines: list[str] = [
        r"{\rtf1\ansi\deff0",
        r"{\fonttbl{\f0 Helvetica;}}",
        r"\viewkind4\uc1",
    ]

    ordered_counters: dict[int, int] = {}

    for block in document.blocks:
        if block.kind == "table":
            ordered_counters.clear()
            for row in block.rows:
                row_text = "\t".join("".join(run.text for run in cell.runs).replace("\n", " ") for cell in row.cells)
                lines.append(rf"\pard\sa60 {_rtf_escape(row_text)}\par")
            continue
        if block.kind == "image":
            ordered_counters.clear()
            label = block.image_name or "image"
            lines.append(rf"\pard\sa120 {_rtf_escape(f'[Image: {label}]')}\par")
            continue

        content = _render_runs(block.runs)
        if block.kind == "heading":
            ordered_counters.clear()
            level = min(max(block.level, 1), 6)
            # Simple heading sizing: h1=36pt, h2=32pt, ..., h6=24pt (in half-points)
            size = max(24, 44 - (level - 1) * 4)
            lines.append(rf"\pard\sa120\b\fs{size} {content}\b0\fs24\par")
        elif block.kind == "list_item":
            if block.list_type == "ordered":
                n = ordered_counters.get(block.level, 0) + 1
                ordered_counters[block.level] = n
                prefix = _rtf_escape(f"{n}. ")
            else:
                ordered_counters.clear()
                prefix = r"\bullet\tab "
            lines.append(rf"\pard\sa60 {prefix}{content}\par")
        else:
            ordered_counters.clear()
            lines.append(rf"\pard\sa120 {content}\par")

    lines.append("}")
    return "\n".join(lines).encode("utf-8")
