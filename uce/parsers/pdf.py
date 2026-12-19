from __future__ import annotations

import re
import zlib

from uce.model import Block, Document, TableCell, TableRow, TextRun


def _decode_pdf_string(s: str) -> str:
    # Decode PDF literal string escapes. Accepts either '(...)' or raw inner content.
    if len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        s = s[1:-1]
    out: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= len(s):
            break
        nxt = s[i]
        if nxt in "nrtbf":
            out.append({"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}[nxt])
            i += 1
        elif nxt in ("\\", "(", ")"):
            out.append(nxt)
            i += 1
        elif nxt.isdigit():
            # octal up to 3 digits
            m = re.match(r"[0-7]{1,3}", s[i:])
            if m:
                out.append(chr(int(m.group(0), 8)))
                i += len(m.group(0))
            else:
                i += 1
        elif nxt == "\n":
            i += 1
        elif nxt == "\r":
            i += 1
            if i < len(s) and s[i] == "\n":
                i += 1
        else:
            out.append(nxt)
            i += 1
    return "".join(out)


def _decode_pdf_hex_string(token: str) -> str:
    inner = token.strip()
    if len(inner) >= 2 and inner[0] == "<" and inner[-1] == ">":
        inner = inner[1:-1]
    inner = re.sub(r"\s+", "", inner)
    if not inner:
        return ""
    if len(inner) % 2 == 1:
        inner += "0"
    try:
        raw = bytes.fromhex(inner)
    except ValueError:
        return ""
    # Try UTF-16BE (common for identity-like encodings / custom CMaps)
    if len(raw) % 2 == 0 and len(raw) >= 2:
        try:
            decoded = raw.decode("utf-16-be")

            def _score(s: str) -> float:
                if not s:
                    return 0.0
                good = sum(1 for c in s if c.isprintable() or c in "\n\r\t")
                letters = sum(1 for c in s if ("A" <= c <= "Z") or ("a" <= c <= "z") or c == " ")
                lower = sum(1 for c in s if ("a" <= c <= "z"))
                common = sum(1 for c in s if c.isalnum() or c in " \n\r\t.,;:!?'-()/&%")
                return (good / len(s)) * 0.3 + (letters / len(s)) * 0.25 + (lower / len(s)) * 0.15 + (common / len(s)) * 0.3

            best = decoded
            best_score = _score(decoded)
            # Some PDFs obfuscate by adding a constant offset to code points (e.g. +29).
            # Try small shifts to recover readable text.
            for shift in (-29, -32, -31, -30, 29, 32, 31, 30, -1, 1, -3, 3):
                shifted = "".join(chr((ord(c) + shift) % 0x110000) for c in decoded)
                sc = _score(shifted)
                if sc > best_score:
                    best, best_score = shifted, sc
            decoded = best
            printable = sum(1 for c in decoded if c.isprintable() or c in "\n\r\t")
            if printable >= max(1, len(decoded) * 0.7):
                cleaned = "".join(c for c in decoded if c.isprintable() or c in "\n\r\t")
                return cleaned
        except Exception:
            pass
    for enc in ("latin-1", "cp1252", "utf-8"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("latin-1", errors="ignore")


def _extract_streams(data: bytes) -> list[bytes]:
    """Extract decoded content from stream objects.

    Supports uncompressed streams and FlateDecode.
    """
    streams: list[bytes] = []
    # Find ">> stream" boundaries without a backtracking DOTALL regex
    # (which is quadratic on large files).
    pattern = re.compile(rb">>\s*stream\r?\n")
    for m in pattern.finditer(data):
        # The stream dictionary is the "<< ... >>" immediately before.
        dict_start = data.rfind(b"<<", 0, m.start())
        if dict_start == -1:
            continue
        dict_raw = data[dict_start:m.start()]
        start = m.end()
        end = data.find(b"endstream", start)
        if end == -1:
            continue
        stream_data = data[start:end]
        # Strip trailing CR/LF before endstream.
        if stream_data.endswith(b"\r\n"):
            stream_data = stream_data[:-2]
        elif stream_data.endswith(b"\n"):
            stream_data = stream_data[:-1]

        # Check filters.
        if b"/FlateDecode" in dict_raw:
            try:
                stream_data = zlib.decompress(stream_data)
            except Exception:
                # Try raw deflate.
                try:
                    stream_data = zlib.decompress(stream_data, -15)
                except Exception:
                    continue
        elif b"/Filter" in dict_raw:
            # Unsupported filter; skip.
            continue

        streams.append(stream_data)
    return streams


# Font style map: F1 regular, F2 bold, F3 italic, F4 bold+italic.
_FONT_STYLE = {
    "F1": (False, False),
    "F2": (True, False),
    "F3": (False, True),
    "F4": (True, True),
}


def _alignment_from_x(x: float | None, page_width: float = 612.0) -> str | None:
    if x is None:
        return None
    if x >= page_width * 0.75:
        return "right"
    if x <= page_width * 0.25:
        return "left"
    return "center"


def _pdf_color_hex(color: tuple[float, float, float]) -> str:
    """Convert a PDF fill color (r,g,b in 0..1) to a DOCX color value (hex, no '#')."""
    r = min(255, max(0, int(round(color[0] * 255))))
    g = min(255, max(0, int(round(color[1] * 255))))
    b = min(255, max(0, int(round(color[2] * 255))))
    return f"{r:02X}{g:02X}{b:02X}"


_WS_RUN_RE = re.compile(r"[ \t\r\n\f\0]+")
_LIT_SPECIAL_RE = re.compile(r"[()\\]")
_PLAIN_TOK_RE = re.compile(r"[^ \t\r\n\f\0()<>\[\]]+")
_IDENTITY_CTM = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]


def _parse_content_items(stream: bytes, page_width: float = 612.0) -> list[dict]:
    """Parse a PDF content stream into lines of text items.

    Each line is a dict with keys: alignment, x, y, items.
    `items` is a list of dicts with keys: text, font_size, bold, italic, color.
    Handles common operators: Tf, Tm/Td/TD (position/line breaks), T*, Tj, TJ,
    plus color operators (rg/g/k), TL and the CTM (cm/q/Q) so positions are
    reported in page space.
    """
    text = stream.decode("latin-1", errors="ignore")
    lines: list[dict] = []
    current_font = "F1"
    current_size = 11.0
    cur_x: float | None = None
    cur_y: float | None = None
    line_x: float | None = None
    line_items: list[dict] = []
    # Current non-stroking color (rg/g/k) and TL leading.
    cur_color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    tl_value: float | None = None
    # Current transformation matrix [a, b, c, d, e, f] and graphics-state stack.
    ctm: list[float] = _IDENTITY_CTM[:]
    ctm_stack: list[list[float]] = []

    def to_page(px: float, py: float) -> tuple[float, float]:
        a, b, c, d, e, f = ctm
        return a * px + c * py + e, b * px + d * py + f

    def flush_line():
        nonlocal line_items, line_x
        if line_items:
            # merge adjacent runs with identical style
            merged: list[dict] = []
            for it in line_items:
                if merged and merged[-1]["bold"] == it["bold"] and merged[-1]["italic"] == it["italic"] and merged[-1]["font_size"] == it["font_size"] and merged[-1].get("color") == it.get("color"):
                    merged[-1]["text"] += it["text"]
                else:
                    merged.append(dict(it))
            # drop lines that are just whitespace
            if any(it["text"].strip() for it in merged):
                px, py = line_x, cur_y
                if px is not None and py is not None and ctm != _IDENTITY_CTM:
                    px, py = to_page(px, py)
                lines.append({
                    "alignment": _alignment_from_x(px, page_width),
                    "items": merged,
                    "y": py,
                    "x": px,
                })
        line_items = []
        line_x = None

    def ensure_line():
        nonlocal line_x
        if line_x is None:
            line_x = cur_x

    # Tokenizer for PDF content stream (jumps over runs instead of per-char loops).
    n = len(text)

    def read_token(j):
        m = _WS_RUN_RE.match(text, j)
        if m is not None:
            j = m.end()
        if j >= n:
            return None, j
        ch = text[j]
        if ch == '(':
            # literal string (supports balanced nested parentheses)
            depth = 0
            k = j
            while k < n:
                m = _LIT_SPECIAL_RE.search(text, k)
                if m is None:
                    k = n
                    break
                p = m.start()
                c = text[p]
                if c == '\\':
                    k = p + 2
                    continue
                if c == '(':
                    depth += 1
                else:
                    depth -= 1
                    if depth == 0:
                        return ('str', text[j:p + 1]), p + 1
                k = p + 1
            return ('str', text[j:n]), n
        if ch == '<' and j + 1 < n and text[j + 1] == '<':
            # Dictionary << ... >> : skip the whole thing.
            k = text.find('>>', j + 2)
            if k == -1:
                return ('tok', '<<'), n
            return ('tok', '<<'), k + 2
        if ch == '<':
            k = text.find('>', j + 1)
            if k == -1:
                return ('hex', text[j:]), n
            return ('hex', text[j:k + 1]), k + 1
        if ch == '[':
            return ('arr_start', '['), j + 1
        if ch == ']':
            return ('arr_end', ']'), j + 1
        m = _PLAIN_TOK_RE.match(text, j)
        if m is None:
            # Stray delimiter character (e.g. ')' or '>'); consume one char.
            return ('tok', ch), j + 1
        return ('tok', m.group(0)), m.end()

    # Collect tokens in sequence but also need to handle arrays for TJ
    tokens = []
    j = 0
    while j < n:
        t, j2 = read_token(j)
        if t is None:
            break
        if j2 is None or j2 <= j:
            # No forward progress (e.g. '<<' dict); stop to avoid an infinite loop.
            break
        tokens.append(t)
        j = j2

    # Interpret tokens
    k = 0
    # stack for operands
    stack = []
    while k < len(tokens):
        kind, val = tokens[k]
        k += 1
        if kind in ('str', 'hex'):
            stack.append((kind, val))
            continue
        if kind == 'arr_start':
            arr = []
            # read until arr_end
            while k < len(tokens) and tokens[k][0] != 'arr_end':
                ak, av = tokens[k]; k += 1
                if ak in ('str', 'hex', 'tok'):
                    arr.append((ak, av))
            if k < len(tokens) and tokens[k][0] == 'arr_end':
                k += 1
            stack.append(('arr', arr))
            continue
        if kind != 'tok':
            continue
        op = val
        if op == 'Tf' and len(stack) >= 2:
            # /FontName size Tf
            size_tok = stack[-1]
            font_tok = stack[-2]
            if size_tok[0] == 'tok' and font_tok[0] == 'tok':
                try:
                    current_size = float(size_tok[1])
                except Exception:
                    pass
                fname = font_tok[1]
                if fname.startswith('/'):
                    fname = fname[1:]
                # normalize font key for our writer's F1..F4 convention
                if re.fullmatch(r'F\d+', fname):
                    current_font = fname
                else:
                    current_font = fname  # unknown; style lookup will default
            stack.clear()
        elif op == 'Tm' and len(stack) >= 6:
            try:
                vals = [float(t[1]) for t in stack[-6:] if t[0] == 'tok']
                if len(vals) == 6:
                    new_x, new_y = vals[4], vals[5]
                    # new line if y changed significantly or first position
                    if cur_y is None or abs(new_y - cur_y) > 0.5:
                        flush_line()
                        cur_x, cur_y = new_x, new_y
                        line_x = new_x
                    else:
                        # same line, maybe x moved (treat as space if gap)
                        if line_items and cur_x is not None and (new_x - cur_x) > 5:
                            # add a space to last run
                            line_items[-1]["text"] += " "
                        cur_x = new_x
                        if line_x is None:
                            line_x = new_x
            except Exception:
                pass
            stack.clear()
        elif op in ('Td', 'TD') and len(stack) >= 2:
            try:
                tx = float(stack[-2][1]); ty = float(stack[-1][1])
                # ty != 0 means a new line
                if ty != 0:
                    flush_line()
                    cur_y = (cur_y or 0) + ty
                    cur_x = (cur_x or 0) + tx
                    line_x = cur_x
                else:
                    cur_x = (cur_x or 0) + tx
                    ensure_line()
            except Exception:
                pass
            stack.clear()
        elif op == 'T*':
            flush_line()
            # move to next line (y unknown without leading); keep x
            cur_y = (cur_y or 0)  # unknown delta; just force new line
            line_x = cur_x
            stack.clear()
        elif op == 'Tj' and stack:
            tok = stack[-1]
            if tok[0] == 'str':
                s = _decode_pdf_string(tok[1])
            elif tok[0] == 'hex':
                s = _decode_pdf_hex_string(tok[1])
            else:
                s = ''
            if s:
                ensure_line()
                bold, italic = _FONT_STYLE.get(current_font, (False, False))
                line_items.append({"text": s, "font_size": current_size, "bold": bold, "italic": italic, "color": _pdf_color_hex(cur_color)})
            stack.clear()
        elif op == 'TJ' and stack:
            arr = stack[-1]
            if arr[0] == 'arr':
                parts = []
                for ak, av in arr[1]:
                    if ak == 'str':
                        parts.append(_decode_pdf_string(av))
                    elif ak == 'hex':
                        parts.append(_decode_pdf_hex_string(av))
                    elif ak == 'tok':
                        # numeric adjustment; large negative usually means space
                        try:
                            num = float(av)
                            # heuristic: negative kerning values indicate a space (threshold depends on font units)
                            if num < -100:
                                parts.append(' ')
                        except Exception:
                            pass
                s = ''.join(parts)
                if s.strip():
                    ensure_line()
                    bold, italic = _FONT_STYLE.get(current_font, (False, False))
                    line_items.append({"text": s, "font_size": current_size, "bold": bold, "italic": italic, "color": _pdf_color_hex(cur_color)})
            stack.clear()
        elif op == 'BT':
            # BT resets the text matrix (not the CTM).
            cur_x = 0.0
            cur_y = 0.0
            stack.clear()
        elif op in ('q', 'Q', 'cm'):
            if op == 'cm' and len(stack) >= 6:
                try:
                    vals = [float(t[1]) for t in stack[-6:] if t[0] == 'tok']
                    if len(vals) == 6:
                        a, b, c, d, e, f = vals
                        A, B, C, D, E, F = ctm
                        ctm = [
                            a * A + b * C, a * B + b * D,
                            c * A + d * C, c * B + d * D,
                            e * A + f * C + E, e * B + f * D + F,
                        ]
                except Exception:
                    pass
            elif op == 'q':
                ctm_stack.append(ctm[:])
            elif op == 'Q':
                if ctm_stack:
                    ctm = ctm_stack.pop()
            stack.clear()
        elif op == 'ET':
            flush_line()
            stack.clear()
        else:
            # Keep operands (names/numbers) on stack; clear on unknown operators.
            if op in ('rg', 'g', 'k', 'TL'):
                n = {'rg': 3, 'g': 1, 'k': 4, 'TL': 1}[op]
                if len(stack) >= n:
                    try:
                        vals = [float(t[1]) for t in stack[-n:]]
                        if op == 'rg':
                            cur_color = (vals[0], vals[1], vals[2])
                        elif op == 'g':
                            cur_color = (vals[0], vals[0], vals[0])
                        elif op == 'k':
                            cur_color = (1.0 - vals[0], 1.0 - vals[0], 1.0 - vals[0])
                        else:  # TL
                            tl_value = vals[0]
                    except Exception:
                        pass
                stack.clear()
            elif op.startswith('/'):
                stack.append((kind, val))
            else:
                try:
                    float(op)
                    stack.append((kind, val))
                except Exception:
                    if op.isalpha() or op in ("'", '"'):
                        stack.clear()
                    # else ignore punctuation
    flush_line()
    return lines


def _find_pdf_tables(stream: bytes, lines: list[dict]) -> list[Block]:
    """Detect simple vector-drawn tables in a content stream.

    Only `re` rectangles that are thin horizontal or vertical lines are
    considered (i.e. table rules), at least two of each, and at least one
    text item must fall inside the grid. Arbitrary boxes/frames are ignored.
    Text items (by baseline y and left x) are assigned to grid cells.
    """
    text = stream.decode("latin-1", errors="ignore")
    ys: set[float] = set()
    xs: set[float] = set()
    for m in re.finditer(r"([-+0-9.]+)\s+([-+0-9.]+)\s+([-+0-9.]+)\s+([-+0-9.]+)\s+re\b", text):
        try:
            x, y, w, h = (float(m.group(i)) for i in range(1, 5))
        except ValueError:
            continue
        x2, y2 = x + w, y + h
        # Horizontal rule: height ~ 0, width > 0.
        if abs(y2 - y) <= 1e-6 and abs(x2 - x) > 1e-6:
            ys.add(round(y, 2))
        # Vertical rule: width ~ 0, height > 0.
        elif abs(x2 - x) <= 1e-6 and abs(y2 - y) > 1e-6:
            xs.add(round(x, 2))
    if len(ys) < 2 or len(xs) < 2:
        return []

    # A real table needs text items placed in the grid cells.
    has_text = any(
        line.get("y") is not None and line.get("x") is not None
        for line in lines
    )
    if not has_text:
        return []

    ys_sorted = sorted(ys)
    xs_sorted = sorted(xs)
    grid: list[list[list[dict]]] = [[[] for _ in xs_sorted] for _ in ys_sorted]
    for line in lines:
        y = line.get("y")
        x = line.get("x")
        if y is None or x is None:
            continue
        below = [i for i in range(len(ys_sorted)) if ys_sorted[i] <= y + 1e-6]
        right = [j for j in range(len(xs_sorted)) if xs_sorted[j] > x + 1e-6]
        if not below or not right:
            continue
        row = below[-1]
        col = right[0]
        for it in line["items"]:
            grid[row][col].append(it)

    rows: list[TableRow] = []
    for r in range(len(ys_sorted)):
        row = TableRow()
        for c in range(len(xs_sorted)):
            runs: list[TextRun] = []
            for it in grid[r][c]:
                runs.append(TextRun(
                    text=it["text"],
                    bold=it["bold"],
                    italic=it["italic"],
                    font_size=it["font_size"],
                    color=it.get("color"),
                ))
            row.cells.append(TableCell(runs=runs))
        rows.append(row)
    return [Block(kind="table", rows=rows)]


def parse_pdf(content: bytes | str) -> Document:
    """Parse a PDF into the UCE document model.

    Primary path: pypdfium2 (pdfium engine) for accurate text decoding and
    layout (see ``uce.parsers.pdf_pdfium``), with colors/leading hints from
    the content-stream parser.  Falls back to the heuristic content-stream
    parser below when pdfium is unavailable or yields no text.
    """
    if isinstance(content, str):
        raise ValueError("PDF content must be bytes")
    if not content.startswith(b"%PDF"):
        raise ValueError("Invalid PDF document")

    try:
        from uce.parsers.pdf_pdfium import parse_pdf_with_pdfium

        doc = parse_pdf_with_pdfium(content)
        if doc is not None and doc.blocks:
            return doc
    except Exception:
        pass
    return _parse_pdf_legacy(content)


def _parse_pdf_legacy(content: bytes) -> Document:
    """Heuristic content-stream parser (fallback when pdfium is unavailable).

    Extracts text from simple PDF content streams (uncompressed or
    FlateDecode) using Tj/TJ/Td/Tm/T* operators.  It does not implement full
    PDF layout, fonts, encodings, or object-stream parsing.
    """
    streams = _extract_streams(content)
    blocks: list[Block] = []
    for stream in streams:
        # Skip non-text streams heuristically.
        if b"BT" not in stream or (b"Tj" not in stream and b"TJ" not in stream and b"T*" not in stream):
            continue
        tl_match = re.search(rb"TL\s+([0-9.]+)", stream)
        tl = float(tl_match.group(1)) if tl_match else None
        lines = _parse_content_items(stream)
        prev_y = None
        for line in lines:
            runs = [
                TextRun(
                    text=item["text"],
                    bold=item["bold"],
                    italic=item["italic"],
                    font_size=item["font_size"],
                    color=item.get("color"),
                )
                for item in line["items"]
            ]
            block = Block(kind="paragraph", runs=runs, alignment=line["alignment"])
            # Line spacing: gap between consecutive baseline y positions.
            y = line.get("y")
            if prev_y is not None and y is not None:
                gap = abs(y - prev_y)
                if gap > 0:
                    block.leading = gap
            if tl is not None:
                block.leading = tl
            blocks.append(block)
            if y is not None:
                prev_y = y

        # Vector-drawn table (re rectangles) for this stream.
        blocks.extend(_find_pdf_tables(stream, lines))

    # Trim trailing empty blocks.
    while len(blocks) > 1 and blocks[-1].text() == "":
        blocks.pop()

    if not blocks:
        blocks = [Block(kind="paragraph", runs=[TextRun(text="")])]
    return Document(blocks=blocks)
