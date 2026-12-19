from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# Files at or below this size are processed fully in memory.
IN_MEMORY_LIMIT = 1 * 1024 * 1024  # 1 MB


@dataclass
class LoadedInput:
    data: bytes
    temp_path: Path | None = None

    def cleanup(self) -> None:
        if self.temp_path is None:
            return
        try:
            self.temp_path.unlink(missing_ok=True)
        except OSError:
            # Best-effort cleanup; caller should not fail a successful conversion
            # because a temp file could not be removed immediately.
            pass


def _safe_suffix(filename: str) -> str:
    # Never use the uploaded filename as a storage path. Only preserve a sanitized
    # extension for tooling that benefits from it.
    ext = Path(filename).suffix.lower()
    if not ext or len(ext) > 10:
        return ""
    if not ext[1:].isalnum():
        return ""
    return ext


def load_bytes(data: bytes, *, filename: str = "") -> LoadedInput:
    """Load bytes using memory or a temporary file based on size."""
    if len(data) <= IN_MEMORY_LIMIT:
        return LoadedInput(data=data, temp_path=None)

    suffix = _safe_suffix(filename)
    fd, path_str = tempfile.mkstemp(prefix="uce_input_", suffix=suffix)
    path = Path(path_str)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        # Read back from the temp file to follow the disk-backed path.
        data = path.read_bytes()
        return LoadedInput(data=data, temp_path=path)
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_stream(stream: BinaryIO, *, filename: str = "", max_bytes: int) -> LoadedInput:
    """Read an upload stream into memory or a temp file.

    The uploaded filename is never used as the storage path.
    """
    suffix = _safe_suffix(filename)
    chunk_size = 64 * 1024
    total = 0
    buffer = bytearray()
    temp_path: Path | None = None
    temp_file = None

    try:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"File too large (max {max_bytes} bytes for Phase 1)")

            if temp_file is None and total <= IN_MEMORY_LIMIT:
                buffer.extend(chunk)
                continue

            if temp_file is None:
                fd, path_str = tempfile.mkstemp(prefix="uce_input_", suffix=suffix)
                temp_path = Path(path_str)
                temp_file = os.fdopen(fd, "w+b")
                temp_file.write(buffer)
                buffer.clear()

            temp_file.write(chunk)

        if temp_file is not None:
            temp_file.flush()
            temp_file.seek(0)
            data = temp_file.read()
            temp_file.close()
            return LoadedInput(data=data, temp_path=temp_path)

        return LoadedInput(data=bytes(buffer), temp_path=None)
    except Exception:
        if temp_file is not None:
            try:
                temp_file.close()
            except OSError:
                pass
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
