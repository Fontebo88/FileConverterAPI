from __future__ import annotations

from uce.model import Block, Document, TextRun
from uce.util import decode_text


def parse_txt(content: bytes | str) -> Document:
    text = decode_text(content) if isinstance(content, bytes) else content
    # Normalize newlines but preserve empty lines as paragraph breaks.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[Block] = []
    for line in lines:
        blocks.append(Block(kind="paragraph", runs=[TextRun(text=line)]))
    if not blocks:
        blocks.append(Block(kind="paragraph", runs=[TextRun(text="")]))
    return Document(blocks=blocks)
