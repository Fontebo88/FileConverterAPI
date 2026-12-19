from __future__ import annotations

import io
import os
import sys
from pathlib import Path

# Ensure project root is importable when run directly.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from uce.engine import convert_bytes


def main() -> int:
    samples = {
        "sample.txt": b"Hello world\n\nThis is a test.\n- item?\n",
        "sample.md": b"# Title\n\nThis is **bold** and *italic*.\n\n- one\n- two\n\n1. first\n2. second\n",
        "sample.html": b"<!DOCTYPE html><html><body><h1>Title</h1><p>Hello <strong>bold</strong> and <em>italic</em>.</p><ul><li>one</li><li>two</li></ul></body></html>",
        "sample.rtf": b"{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Helvetica;}}\\viewkind4\\uc1\\pard\\sa120\\b Title\\b0\\par\\pard\\sa120 Hello \\b bold\\b0  and \\i italic\\i0 .\\par\\pard\\sa60 \\bullet\\tab one\\par\\pard\\sa60 \\bullet\\tab two\\par}",
    }
    # Add binary format samples generated from our own writers.
    docx_sample, _ = convert_bytes("sample.md", samples["sample.md"], "docx")
    samples["sample.docx"] = docx_sample
    pdf_sample, _ = convert_bytes("sample.txt", samples["sample.txt"], "pdf")
    samples["sample.pdf"] = pdf_sample

    formats = ["txt", "md", "html", "rtf", "docx", "pdf"]
    failures: list[str] = []

    for src_name, data in samples.items():
        for target in formats:
            try:
                out, out_fmt = convert_bytes(src_name, data, target)
                assert out_fmt == target
                assert isinstance(out, bytes)
                assert len(out) > 0
                # Basic sanity: output should be parseable back by our own parser.
                out_name = f"out.{target}"
                back, _ = convert_bytes(out_name, out, "txt")
                assert isinstance(back, bytes)
                print(f"OK  {src_name} -> {target} ({len(out)} bytes)")
            except Exception as exc:
                failures.append(f"FAIL {src_name} -> {target}: {exc}")
                print(failures[-1])

    # API smoke test with TestClient if available.
    try:
        from fastapi.testclient import TestClient
        from api.main import app

        os.environ["UCE_API_KEY"] = "test-secret"
        import api.main as main_mod

        main_mod.API_KEY = "test-secret"
        client = TestClient(app)
        resp = client.post(
            "/api/v1/convert",
            headers={"Authorization": "Bearer test-secret"},
            files={"file": ("hello.txt", b"Hello from API", "text/plain")},
            data={"target_format": "html"},
        )
        if resp.status_code != 200:
            failures.append(f"FAIL API convert status={resp.status_code} body={resp.text}")
            print(failures[-1])
        else:
            assert b"Hello from API" in resp.content
            print(f"OK  API /api/v1/convert -> html ({len(resp.content)} bytes)")

        # auth failure
        resp2 = client.post(
            "/api/v1/convert",
            headers={"Authorization": "Bearer wrong"},
            files={"file": ("hello.txt", b"Hello", "text/plain")},
            data={"target_format": "html"},
        )
        assert resp2.status_code == 401
        print("OK  API auth rejection")
    except Exception as exc:
        failures.append(f"FAIL API smoke: {exc}")
        print(failures[-1])

    if failures:
        print(f"\n{len(failures)} failure(s)")
        return 1
    print(f"\nAll smoke tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
