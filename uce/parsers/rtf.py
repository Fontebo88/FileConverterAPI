from __future__ import annotations

import re

from uce.model import Block, Document, TextRun
from uce.util import decode_text

# Groups whose content should be ignored.
_SKIP_DESTINATIONS = {
    "fonttbl",
    "colortbl",
    "stylesheet",
    "info",
    "pict",
    "header",
    "footer",
    "headerf",
    "footerf",
    "xn",
    "xe",
    "tc",
    "txe",
    "generator",
    "themedata",
    "datastore",
}


def _strip_rtf_bytes(content: bytes | str) -> str:
    # RTF is usually ASCII with escapes; but it may contain bytes in codepages.
    # Decode permissively.
    if isinstance(content, str):
        return content
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def parse_rtf(content: bytes | str) -> Document:
    """Parse a basic RTF document into the UCE document model.

    This is a Phase 1 basic parser: it supports paragraphs, basic bold/italic
    runs, and simple list markers. It ignores font/color/style tables and other
    non-content groups.
    """
    raw = _strip_rtf_bytes(content)
    if not raw.lstrip().startswith("{\\rtf"):
        # Be tolerant if detection already validated, but keep a guard.
        if "{\\rtf" not in raw[:20].lower():
            raise ValueError("Invalid RTF document")

    blocks: list[Block] = []
    runs: list[TextRun] = []
    current_text: list[str] = []
    bold = False
    italic = False
    skip_group_depth = 0
    group_stack: list[dict] = []  # saved state per group
    # Destination control word for current group (if any).
    dest_stack: list[str | None] = [None]
    i = 0
    n = len(raw)
    # Track whether the current paragraph is a list item.
    current_list_type: str | None = None
    pending_bullet = False

    def flush_text() -> None:
        if not current_text:
            return
        text = "".join(current_text)
        current_text.clear()
        if text == "":
            return
        if runs and runs[-1].bold == bold and runs[-1].italic == italic:
            runs[-1].text += text
        else:
            runs.append(TextRun(text=text, bold=bold, italic=italic))

    def flush_block() -> None:
        nonlocal runs, current_list_type, pending_bullet
        flush_text()
        text_content = "".join(r.text for r in runs).strip("\n")
        # Detect simple bullet/number markers at start.
        list_type = current_list_type
        cleaned_runs = list(runs)
        if pending_bullet and list_type is None:
            list_type = "unordered"
        if list_type is None:
            # Heuristic: leading bullet char
            joined = "".join(r.text for r in cleaned_runs)
            if joined.startswith("\u2022\t") or joined.startswith("\u2022 "):
                list_type = "unordered"
                _trim_leading(cleaned_runs, 2)
            elif joined.startswith("-\t") or joined.startswith("- "):
                list_type = "unordered"
                _trim_leading(cleaned_runs, 2)
            else:
                m = re.match(r"^(\d+)[\.\)]\s+", joined)
                if m:
                    list_type = "ordered"
                    _trim_leading(cleaned_runs, len(m.group(0)))

        # Normalize runs
        norm: list[TextRun] = []
        for r in cleaned_runs:
            if not r.text:
                continue
            if norm and norm[-1].bold == r.bold and norm[-1].italic == r.italic:
                norm[-1].text += r.text
            else:
                norm.append(TextRun(text=r.text, bold=r.bold, italic=r.italic))
        if not norm:
            norm = [TextRun(text="")]

        kind = "list_item" if list_type else "paragraph"
        blocks.append(Block(kind=kind, runs=norm, level=1, list_type=list_type))
        runs = []
        current_list_type = None
        pending_bullet = False

    def _trim_leading(runs_list: list[TextRun], count: int) -> None:
        remaining = count
        while runs_list and remaining > 0:
            if len(runs_list[0].text) <= remaining:
                remaining -= len(runs_list[0].text)
                runs_list.pop(0)
            else:
                runs_list[0].text = runs_list[0].text[remaining:]
                remaining = 0

    def in_skip_destination() -> bool:
        return any(d in _SKIP_DESTINATIONS for d in dest_stack if d)

    while i < n:
        ch = raw[i]
        if ch == "{":
            # Start group. Save state.
            group_stack.append({"bold": bold, "italic": italic})
            # Peek ahead for destination like {\*\destination or {\fonttbl
            j = i + 1
            dest = None
            if j < n and raw[j] == "\\":
                # could be \* or a control word
                k = j + 1
                if k < n and raw[k] == "*":
                    # ignorable destination marker {\*\
                    k2 = k + 1
                    if k2 < n and raw[k2] == "\\":
                        m = re.match(r"[a-zA-Z]+", raw[k2 + 1 :])
                        if m:
                            dest = m.group(0).lower()
                else:
                    m = re.match(r"[a-zA-Z]+", raw[j + 1 :])
                    if m:
                        name = m.group(0).lower()
                        if name in _SKIP_DESTINATIONS:
                            dest = name
            dest_stack.append(dest)
            i += 1
            continue

        if ch == "}":
            flush_text()
            if group_stack:
                state = group_stack.pop()
                bold = state["bold"]
                italic = state["italic"]
            if len(dest_stack) > 1:
                dest_stack.pop()
            i += 1
            continue

        if in_skip_destination():
            # Skip everything until groups balance out; but we still need to
            # handle nested braces.
            if ch == "\\":
                # skip control word/symbol
                i += 1
                if i < n and raw[i].isalpha():
                    while i < n and raw[i].isalpha():
                        i += 1
                    # optional numeric param
                    if i < n and (raw[i].isdigit() or (raw[i] == "-" and i + 1 < n and raw[i + 1].isdigit())):
                        if raw[i] == "-":
                            i += 1
                        while i < n and raw[i].isdigit():
                            i += 1
                    if i < n and raw[i] == " ":
                        i += 1
                    continue
                else:
                    # symbol or \'hh
                    if i < n and raw[i] == "'":
                        i += 3  # \'hh
                    elif i < n:
                        i += 1
                    continue
            else:
                i += 1
                continue

        if ch == "\\":
            i += 1
            if i >= n:
                break
            sym = raw[i]
            if sym.isalpha():
                m = re.match(r"[a-zA-Z]+", raw[i:])
                word = m.group(0).lower() if m else ""
                i += len(word)
                # optional numeric parameter
                param_match = re.match(r"-?\d+", raw[i:])
                param = None
                if param_match:
                    param = int(param_match.group(0))
                    i += len(param_match.group(0))
                # optional space delimiter
                if i < n and raw[i] == " ":
                    i += 1

                if word == "par":
                    flush_block()
                elif word == "pard":
                    flush_text()
                    bold = False
                    italic = False
                    current_list_type = None
                elif word == "b":
                    flush_text()
                    bold = (param is None or param != 0)
                elif word == "i":
                    flush_text()
                    italic = (param is None or param != 0)
                elif word == "tab":
                    current_text.append("\t")
                elif word == "line":
                    current_text.append("\n")
                elif word == "emdash":
                    current_text.append("\u2014")
                elif word == "endash":
                    current_text.append("\u2013")
                elif word == "lquote":
                    current_text.append("\u2018")
                elif word == "rquote":
                    current_text.append("\u2019")
                elif word == "ldblquote":
                    current_text.append("\u201C")
                elif word == "rdblquote":
                    current_text.append("\u201D")
                elif word == "bullet":
                    current_text.append("\u2022")
                elif word == "pnlvlblt":
                    current_list_type = "unordered"
                    pending_bullet = True
                elif word == "pnlvlbody" or word == "pndec":
                    if current_list_type is None:
                        current_list_type = "ordered"
                elif word == "u":
                    # Unicode char: \uN?
                    if param is not None:
                        codepoint = param if param >= 0 else 65536 + param
                        try:
                            current_text.append(chr(codepoint))
                        except ValueError:
                            pass
                        # skip replacement character (usually one char like '?')
                        if i < n and raw[i] == "?":
                            i += 1
                        elif i < n and raw[i] == "\\":
                            # sometimes \'hh replacement
                            pass
                elif word in _SKIP_DESTINATIONS:
                    # Mark current group as skip destination.
                    if dest_stack:
                        dest_stack[-1] = word
                # else ignore unknown control word
                continue
            else:
                # Control symbol
                if sym == "'":
                    # hex escape \'hh
                    hex_digits = raw[i + 1 : i + 3]
                    if len(hex_digits) == 2 and re.fullmatch(r"[0-9a-fA-F]{2}", hex_digits):
                        byte_val = int(hex_digits, 16)
                        # Decode using cp1252 as common RTF default.
                        current_text.append(bytes([byte_val]).decode("cp1252", errors="replace"))
                        i += 3
                        continue
                    i += 1
                    continue
                if sym == "{":
                    current_text.append("{")
                    i += 1
                    continue
                if sym == "}":
                    current_text.append("}")
                    i += 1
                    continue
                if sym == "\\":
                    current_text.append("\\")
                    i += 1
                    continue
                if sym == "~":
                    current_text.append("\u00A0")
                    i += 1
                    continue
                if sym == "_":
                    current_text.append("\u2011")
                    i += 1
                    continue
                # Unknown symbol, skip it.
                i += 1
                continue

        # Plain text
        if ch in ("\r", "\n"):
            i += 1
            continue
        current_text.append(ch)
        i += 1

    # Flush any remaining content.
    if current_text or runs:
        flush_block()

    # Remove leading/trailing empty blocks produced by RTF prolog/epilog.
    while blocks and not "".join(r.text for r in blocks[0].runs).strip():
        # keep a single empty block if it's the only one
        if len(blocks) == 1:
            break
        blocks.pop(0)
    while len(blocks) > 1 and not "".join(r.text for r in blocks[-1].runs).strip():
        blocks.pop()

    if not blocks:
        blocks = [Block(kind="paragraph", runs=[TextRun(text="")])]
    return Document(blocks=blocks)
