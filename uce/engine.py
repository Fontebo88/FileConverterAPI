from __future__ import annotations

from pathlib import Path

from uce.detect import MAX_DOCUMENT_BYTES, detect_format, validate_target_format
from uce.parsers import PARSERS
from uce.storage import load_bytes
from uce.writers import WRITERS


def convert_bytes(
    filename: str,
    file_data: bytes,
    target_format: str,
    *,
    declared_format: str | None = None,
) -> tuple[bytes, str]:
    """Convert document bytes to the target format.

    Returns (output_bytes, normalized_target_format).
    """
    target = validate_target_format(target_format)

    loaded = load_bytes(file_data, filename=filename)
    try:
        source = detect_format(filename, loaded.data, declared_format=declared_format)
        parser = PARSERS.get(source)
        if parser is None:
            raise ValueError(f"Parser not implemented for format: {source}")

        document = parser(loaded.data)

        writer = WRITERS.get(target)
        if writer is None:
            raise ValueError(f"Writer not implemented for format: {target}")

        output = writer(document)
        return output, target
    finally:
        loaded.cleanup()


def convert_file(
    input_path: str | Path,
    target_format: str,
    output_path: str | Path | None = None,
) -> Path:
    """Convert a file on disk and write the result.

    This reads the input as bytes (using a temp-file backed path for large files
    via the storage layer) and writes the converted output to `output_path`.
    If `output_path` is not provided, the output is written next to the input
    with the target extension.
    """
    in_path = Path(input_path)
    if not in_path.exists() or not in_path.is_file():
        raise ValueError(f"Input file not found: {in_path}")

    data = in_path.read_bytes()
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"File too large (max {MAX_DOCUMENT_BYTES} bytes for Phase 1)")

    output, target = convert_bytes(in_path.name, data, target_format)
    out_path = Path(output_path) if output_path else in_path.with_suffix(f".{target}")
    out_path.write_bytes(output)
    return out_path


# Backward-friendly name used in the spec.
def convert(filename: str, file_data: bytes, target_format: str) -> bytes:
    output, _target = convert_bytes(filename, file_data, target_format)
    return output
