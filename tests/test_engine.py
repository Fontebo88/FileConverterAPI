from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from uce.detect import detect_format, validate_target_format
from uce.engine import convert_bytes, convert_file


class TestDetect(unittest.TestCase):
    def test_detect_txt(self):
        self.assertEqual(detect_format("a.txt", b"hello"), "txt")

    def test_detect_rejects_empty(self):
        with self.assertRaises(ValueError):
            detect_format("a.txt", b"")

    def test_detect_rejects_unsupported(self):
        with self.assertRaises(ValueError):
            detect_format("a.exe", b"MZ")

    def test_detect_rejects_mismatch_declared(self):
        with self.assertRaises(ValueError):
            detect_format("a.txt", b"hello", declared_format="html")

    def test_detect_rejects_fake_pdf(self):
        with self.assertRaises(ValueError):
            detect_format("a.pdf", b"%PDF-1.4 but no eof")

    def test_detect_rejects_fake_docx(self):
        with self.assertRaises(ValueError):
            detect_format("a.docx", b"PK....not a docx")

    def test_validate_target(self):
        self.assertEqual(validate_target_format("markdown"), "md")
        with self.assertRaises(ValueError):
            validate_target_format("pdfx")


class TestEngine(unittest.TestCase):
    def test_round_trip_all_formats_to_txt(self):
        samples = {
            "sample.txt": b"Hello world\n\nSecond line",
            "sample.md": b"# Title\n\nHello **bold** and *italic*.\n\n- one\n- two\n",
            "sample.html": b"<html><body><h1>Title</h1><p>Hello <b>bold</b></p><ul><li>one</li></ul></body></html>",
            "sample.rtf": b"{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Helvetica;}}\\pard Hello\\par}",
        }
        # Add generated binary samples.
        samples["sample.docx"], _ = convert_bytes("sample.md", samples["sample.md"], "docx")
        samples["sample.pdf"], _ = convert_bytes("sample.txt", samples["sample.txt"], "pdf")

        for name, data in samples.items():
            for target in ["txt", "md", "html", "rtf", "docx", "pdf"]:
                out, fmt = convert_bytes(name, data, target)
                self.assertEqual(fmt, target)
                self.assertIsInstance(out, bytes)
                self.assertGreater(len(out), 0)
                # must be parseable back
                back, _ = convert_bytes(f"out.{target}", out, "txt")
                self.assertIsInstance(back, bytes)

    def test_convert_file(self):
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "in.txt"
            inp.write_text("Hello file", encoding="utf-8")
            out = convert_file(inp, "html")
            self.assertTrue(out.exists())
            text = out.read_text(encoding="utf-8")
            self.assertIn("Hello file", text)

    def test_pdf_to_docx_preserves_formatting(self):
        import io
        import zipfile

        md = b"# Title\n\nHello **bold** and *italic* world.\n"
        docx, _ = convert_bytes("sample.md", md, "docx")
        pdf, _ = convert_bytes("sample.docx", docx, "pdf")
        out_docx, _ = convert_bytes("sample.pdf", pdf, "docx")

        z = zipfile.ZipFile(io.BytesIO(out_docx))
        xml = z.read("word/document.xml").decode()
        # bold on the heading and on 'bold'
        self.assertIn("<w:b/>", xml)
        # italic on 'italic'
        self.assertIn("<w:i/>", xml)
        # font size: heading uses size 20 -> w:sz 40 (half-points)
        self.assertIn('<w:sz w:val="40"/>', xml)
        # alignment (left) is emitted as w:jc
        self.assertIn('<w:jc w:val="left"/>', xml)

    def test_reject_large_file(self):
        data = b"a" * (10 * 1024 * 1024 + 1)
        with self.assertRaises(ValueError):
            convert_bytes("big.txt", data, "html")


class TestCLI(unittest.TestCase):
    def test_cli_convert(self):
        from uce.cli import main

        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "in.txt"
            outp = Path(td) / "out.html"
            inp.write_text("CLI test", encoding="utf-8")
            code = main(["convert", str(inp), "--to", "html", "-o", str(outp)])
            self.assertEqual(code, 0)
            self.assertTrue(outp.exists())
            self.assertIn("CLI test", outp.read_text(encoding="utf-8"))

    def test_cli_formats(self):
        from uce.cli import main

        code = main(["formats", "--plain"])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
