"""
UCE SDK (stdlib-only) for the UCE REST API.

Usage:
    from uce_sdk import UCEClient

    client = UCEClient("http://127.0.0.1:8000", api_key="dev-local-key")
    client.convert_file("input.docx", "pdf", "output.pdf")
"""

from __future__ import annotations

import json
import mimetypes
import uuid
from pathlib import Path
from typing import Any
from urllib import error, request


class UCEError(Exception):
    """Raised when the UCE API returns an error."""

    def __init__(self, message: str, status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


class UCEClient:
    def __init__(self, base_url: str, api_key: str, timeout: int = 60):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method: str, path: str, *, headers: dict[str, str] | None = None, data: bytes | None = None) -> bytes:
        req = request.Request(
            self.base_url + path,
            data=data,
            headers=self._headers(headers),
            method=method.upper(),
        )
        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read()
        except error.HTTPError as exc:
            body = exc.read()
            payload: Any = None
            message = f"HTTP {exc.code}"
            try:
                payload = json.loads(body.decode("utf-8"))
                if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                    message = payload["error"].get("message", message)
                elif isinstance(payload, dict) and "detail" in payload:
                    message = str(payload["detail"])
            except Exception:
                if body:
                    message = body.decode("utf-8", errors="replace")[:500]
            raise UCEError(message, status=exc.code, payload=payload) from exc
        except error.URLError as exc:
            raise UCEError(f"Could not connect to UCE API: {exc.reason}") from exc

    def health(self) -> dict[str, Any]:
        body = self._request("GET", "/health")
        return json.loads(body.decode("utf-8"))

    def formats(self) -> dict[str, Any]:
        body = self._request("GET", "/api/v1/formats")
        return json.loads(body.decode("utf-8"))

    def convert_bytes(
        self,
        filename: str,
        data: bytes,
        target_format: str,
        *,
        source_format: str | None = None,
    ) -> bytes:
        """Convert in-memory bytes and return converted bytes."""
        boundary = "----UCEBoundary" + uuid.uuid4().hex
        content_type, body = _build_multipart(
            boundary=boundary,
            fields={"target_format": target_format, **({"source_format": source_format} if source_format else {})},
            file_field="file",
            filename=filename,
            file_bytes=data,
        )
        return self._request(
            "POST",
            "/api/v1/convert",
            headers={"Content-Type": content_type},
            data=body,
        )

    def convert_file(
        self,
        input_path: str | Path,
        target_format: str,
        output_path: str | Path | None = None,
        *,
        source_format: str | None = None,
    ) -> Path:
        """Convert a local file and write the converted output to disk."""
        in_path = Path(input_path)
        if not in_path.exists() or not in_path.is_file():
            raise FileNotFoundError(f"Input file not found: {in_path}")

        data = in_path.read_bytes()
        converted = self.convert_bytes(
            in_path.name,
            data,
            target_format,
            source_format=source_format,
        )

        out_path = Path(output_path) if output_path else in_path.with_suffix(f".{target_format.lower().lstrip('.')}")
        out_path.write_bytes(converted)
        return out_path


def _build_multipart(
    *,
    boundary: str,
    fields: dict[str, str],
    file_field: str,
    filename: str,
    file_bytes: bytes,
) -> tuple[str, bytes]:
    """Build a multipart/form-data body (stdlib-only)."""
    lines: list[bytes] = []
    bnd = boundary.encode("utf-8")

    for name, value in fields.items():
        lines.append(b"--" + bnd)
        lines.append(f'Content-Disposition: form-data; name="{name}"'.encode("utf-8"))
        lines.append(b"")
        lines.append(str(value).encode("utf-8"))

    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    safe_name = Path(filename).name.replace('"', "")
    lines.append(b"--" + bnd)
    lines.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"'.encode("utf-8")
    )
    lines.append(f"Content-Type: {mime}".encode("utf-8"))
    lines.append(b"")
    lines.append(file_bytes)

    lines.append(b"--" + bnd + b"--")
    lines.append(b"")
    body = b"\r\n".join(lines)
    return f"multipart/form-data; boundary={boundary}", body
