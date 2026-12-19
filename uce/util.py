from __future__ import annotations


def decode_text(data: bytes) -> str:
    """Decode document bytes as text.

    Supports UTF-8 (with or without BOM) and falls back to cp1252 for basic
    legacy text documents. Raises ValueError on undecodable input.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise ValueError("Unable to decode text document; expected UTF-8 or cp1252 text") from exc
