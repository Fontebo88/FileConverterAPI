from __future__ import annotations

import re

from uce.model import Block, Document, TextRun
from uce.util import decode_text

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_ULIST_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OLIST_RE = re.compile(r"^(\s*)(\d+)\.\s+(.*)$")


def _flush_paragraph(lines: list[str], blocks: list[Block]) -> None:
    if not lines:
        return
    text = " ".join(line.strip() for line in lines).strip()
    blocks.append(Block(kind="paragraph", runs=parse_inline_md(text)))
    lines.clear()


def parse_inline_md(text: str) -> list[TextRun]:
    """Parse basic Markdown inline formatting into TextRuns.

    Supports **bold**, __bold__, *italic*, _italic_. Unmatched markers are
    treated as literal text.
    """
    if not text:
        return [TextRun(text="")]

    runs: list[TextRun] = []
    i = 0
    buf: list[str] = []
    bold = False
    italic = False

    def flush() -> None:
        if buf:
            runs.append(TextRun(text="".join(buf), bold=bold, italic=italic))
            buf.clear()

    while i < len(text):
        # Bold markers
        if text.startswith("**", i):
            flush()
            bold = not bold
            i += 2
            continue
        if text.startswith("__", i):
            flush()
            bold = not bold
            i += 2
            continue
        # Italic markers (single * or _). Avoid consuming list markers at line start
        # by relying on block parsing; here we just parse inline content.
        if text[i] == "*" and not text.startswith("**", i):
            flush()
            italic = not italic
            i += 1
            continue
        if text[i] == "_" and not text.startswith("__", i):
            # Treat underscore as italic marker when it looks like formatting.
            prev_is_alnum = i > 0 and text[i - 1].isalnum()
            next_is_alnum = i + 1 < len(text) and text[i + 1].isalnum()
            if prev_is_alnum and next_is_alnum:
                buf.append(text[i])
                i += 1
                continue
            flush()
            italic = not italic
            i += 1
            continue

        # Backslash escape for common markers
        if text[i] == "\\" and i + 1 < len(text) and text[i + 1] in "\\*_#":
            buf.append(text[i + 1])
            i += 2
            continue

        buf.append(text[i])
        i += 1

    flush()
    if not runs:
        runs.append(TextRun(text=""))
    # Merge adjacent runs with identical style.
    merged: list[TextRun] = []
    for run in runs:
        if merged and merged[-1].bold == run.bold and merged[-1].italic == run.italic:
            merged[-1].text += run.text
        else:
            merged.append(run)
    return merged


def parse_md(content: bytes | str) -> Document:
    text = decode_text(content) if isinstance(content, bytes) else content
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[Block] = []
    para_lines: list[str] = []

    for line in lines:
        if not line.strip():
            _flush_paragraph(para_lines, blocks)
            continue

        m = _HEADING_RE.match(line)
        if m:
            _flush_paragraph(para_lines, blocks)
            level = len(m.group(1))
            blocks.append(Block(kind="heading", level=level, runs=parse_inline_md(m.group(2).strip())))
            continue

        m = _OLIST_RE.match(line)
        if m:
            _flush_paragraph(para_lines, blocks)
            blocks.append(
                Block(
                    kind="list_item",
                    list_type="ordered",
                    level=1,
                    runs=parse_inline_md(m.group(3).strip()),
                )
            )
            continue

        m = _ULIST_RE.match(line)
        if m:
            _flush_paragraph(para_lines, blocks)
            blocks.append(
                Block(
                    kind="list_item",
                    list_type="unordered",
                    level=1,
                    runs=parse_inline_md(m.group(2).strip()),
                )
            )
            continue

        para_lines.append(line)

    _flush_paragraph(para_lines, blocks)
    if not blocks:
        blocks.append(Block(kind="paragraph", runs=[TextRun(text="")]))
    return Document(blocks=blocks)
