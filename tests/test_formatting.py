from __future__ import annotations

import io
import re
import unittest
import xml.etree.ElementTree as ET
import zipfile

from uce.engine import convert_bytes
from uce.model import Block, Document, TableCell, TableRow, TextRun
from uce.parsers.docx import parse_docx
from uce.writers.docx import write_docx


def _assemble_pdf(objs: list[bytes]) -> bytes:
    out = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref_pos = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref_pos)
    return out


def make_pdf(content: bytes) -> bytes:
    """Build a minimal PDF whose content stream is `content`."""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    return _assemble_pdf(objs)


def make_pdf_with_image(content: bytes) -> bytes:
    """Build a PDF with a 2x2 RGB image XObject named Im1."""
    rgb = bytes([255, 0, 0, 0, 0, 255, 0, 255, 0, 255, 255, 0])
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> /XObject << /Im1 6 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Length %d >>\nstream\n" % len(rgb) + rgb + b"\nendstream",
    ]
    return _assemble_pdf(objs)


def docx_xml(data: bytes) -> str:
    z = zipfile.ZipFile(io.BytesIO(data))
    return z.read("word/document.xml").decode()


class TestPdfFormatting(unittest.TestCase):
    def test_pdf_color_and_line_spacing(self):
        content = (
            b"q 1 0 0 rg BT /F1 12 Tf 72 700 Td (Red) Tj 0 -20 Td (Blue) Tj ET Q"
        )
        pdf = make_pdf(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        # Red is (1,0,0) -> FF0000; blue text inherits the red color here.
        self.assertIn('<w:color w:val="FF0000"/>', xml)
        # Line spacing: gap of 20pt between the two baselines -> leading 20pt
        # (w:line = 400 twips, lineRule="exact").
        self.assertIn('w:line="400"', xml)
        self.assertIn('w:lineRule="exact"', xml)

    def test_pdf_tl_leading(self):
        content = b"TL 24 BT /F1 12 Tf 72 700 Td (Hello) Tj ET"
        pdf = make_pdf(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertIn('w:line="480"', xml)
        self.assertIn('w:lineRule="exact"', xml)

    def test_pdf_text_color_change(self):
        content = (
            b"0 0 1 rg BT /F1 12 Tf 72 700 Td (Blue) Tj ET"
            b" 1 0 0 rg BT /F1 12 Tf 72 660 Td (Red) Tj ET"
        )
        pdf = make_pdf(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertIn('<w:color w:val="0000FF"/>', xml)
        self.assertIn('<w:color w:val="FF0000"/>', xml)


    def test_pdf_table_widths_row_heights_and_alignments(self):
        content = (
            b"0 0 0 rg "
            # Horizontal rules at y=600, 650, 700 spanning x=54..434.
            b"54 700 380 0.8 re f 54 650 380 0.8 re f 54 600 380 0.8 re f "
            # Vertical rules at x=54, 180, 434 (columns 126pt and 254pt wide).
            b"54 600 0.8 100 re f 180 600 0.8 100 re f 434 600 0.8 100 re f "
            # Row 1: centered in col 1, right-aligned in col 2.
            # Row 2: left-aligned in both columns.
            b"BT /F1 12 Tf 113 675 Td (C) Tj 310 0 Td (R) Tj "
            b"-363 -50 Td (L) Tj 126 0 Td (M) Tj ET"
        )
        pdf = make_pdf(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertIn("<w:tbl>", xml)
        # Column widths preserved (126pt and 254pt -> 2520 and 5080 twips).
        self.assertIn('<w:tblW w:w="7600" w:type="dxa"/>', xml)
        self.assertIn('<w:gridCol w:w="2520"/><w:gridCol w:w="5080"/>', xml)
        self.assertIn('<w:tblLayout w:type="fixed"/>', xml)
        # Row heights preserved (50pt -> 1000 twips, at least).
        self.assertIn('<w:trHeight w:val="1000" w:hRule="atLeast"/>', xml)
        # Cell text alignments preserved.
        self.assertIn('<w:pStyle w:val="Normal"/><w:jc w:val="center"/></w:pPr>', xml)
        self.assertIn('<w:pStyle w:val="Normal"/><w:jc w:val="right"/></w:pPr>', xml)
        self.assertEqual(xml.count('<w:jc w:val="left"/>'), 2)
        # Cell vertical alignment is emitted for every cell.
        self.assertEqual(xml.count("w:vAlign"), 4)
        cell_text = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml))
        for text in ("C", "R", "L", "M"):
            self.assertIn(text, cell_text)

    def test_pdf_block_image_preserved(self):
        content = (
            b"q 60 0 0 40 100 600 cm /Im1 Do Q "
            b"BT /F1 12 Tf 72 540 Td (Below image) Tj ET"
        )
        pdf = make_pdf_with_image(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertIn("Below image", xml)
        self.assertIn("<w:drawing>", xml)
        # Display size preserved: 60x40pt -> 762000x508000 EMU.
        self.assertIn('cx="762000"', xml)
        self.assertIn('cy="508000"', xml)
        # The image sits above the text, so its block comes first.
        self.assertLess(xml.index("<w:drawing>"), xml.index("Below image"))
        z = zipfile.ZipFile(io.BytesIO(out))
        media = [n for n in z.namelist() if n.startswith("word/media/")]
        self.assertEqual(len(media), 1)
        data = z.read(media[0])
        self.assertTrue(data.startswith(b"\x89PNG") or data.startswith(b"\xff\xd8\xff"))
        rels = z.read("word/_rels/document.xml.rels").decode()
        self.assertIn("relationships/image", rels)

    def test_pdf_inline_image_preserved_in_text_line(self):
        content = (
            b"q 8 0 0 8 95 696 cm /Im1 Do Q "
            b"BT /F1 12 Tf 72 700 Td (a\\)) Tj 38 0 Td (b\\)) Tj ET"
        )
        pdf = make_pdf_with_image(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertEqual(xml.count("<w:drawing>"), 1)
        # The small image is embedded inside the text paragraph, in reading order.
        self.assertLess(xml.index("a) "), xml.index("<w:drawing>"))
        self.assertLess(xml.index("<w:drawing>"), xml.index("b)"))
        # Small inline image keeps its source size (8x8pt -> 101600 EMU).
        self.assertIn('cx="101600"', xml)
        self.assertIn('cy="101600"', xml)

    def test_pdf_image_only_document_preserved(self):
        content = b"q 100 0 0 50 100 600 cm /Im1 Do Q"
        pdf = make_pdf_with_image(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertIn("<w:drawing>", xml)
        self.assertIn('cx="1270000"', xml)
        self.assertIn('cy="635000"', xml)


def make_image_bytes(
    fmt: str,
    size: tuple[int, int] = (200, 100),
    mode: str = "RGB",
    color=(255, 0, 0),
    exif: dict | None = None,
) -> bytes:
    from PIL import Image

    im = Image.new(mode, size, color)
    buf = io.BytesIO()
    kwargs = {}
    if exif:
        ex = Image.Exif()
        for k, v in exif.items():
            ex[k] = v
        kwargs["exif"] = ex
    im.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


class TestImageToDocx(unittest.TestCase):
    def test_png_to_docx_embeds_original_image_centered(self):
        png = make_image_bytes("PNG", (200, 100))
        out, target = convert_bytes("photo.png", png, "docx")
        self.assertEqual(target, "docx")
        xml = docx_xml(out)
        self.assertIn("<w:drawing>", xml)
        self.assertIn('<w:pPr><w:jc w:val="center"/></w:pPr>', xml)
        # 200x100 px at 96 DPI -> 150x75 pt -> 1905000x952500 EMU.
        self.assertIn('cx="1905000"', xml)
        self.assertIn('cy="952500"', xml)
        z = zipfile.ZipFile(io.BytesIO(out))
        media = [n for n in z.namelist() if n.startswith("word/media/")]
        self.assertEqual(media, ["word/media/image1.png"])
        # Original PNG bytes are embedded untouched.
        self.assertEqual(z.read(media[0]), png)
        rels = z.read("word/_rels/document.xml.rels").decode()
        self.assertEqual(rels.count("relationships/image"), 1)
        for name in z.namelist():
            if name.endswith(".xml") or name.endswith(".rels"):
                ET.fromstring(z.read(name))

    def test_jpeg_extension_alias_and_original_bytes(self):
        jpg = make_image_bytes("JPEG", (100, 50))
        out, _ = convert_bytes("photo.jpeg", jpg, "docx")
        xml = docx_xml(out)
        # 100x50 px -> 75x37.5 pt -> 952500x476250 EMU.
        self.assertIn('cx="952500"', xml)
        self.assertIn('cy="476250"', xml)
        z = zipfile.ZipFile(io.BytesIO(out))
        media = [n for n in z.namelist() if n.startswith("word/media/")]
        self.assertEqual(media, ["word/media/image1.jpg"])
        self.assertEqual(z.read(media[0]), jpg)
        ct = z.read("[Content_Types].xml").decode()
        self.assertTrue("image/jpeg" in ct or 'Extension="jpg"' in ct)

    def test_other_image_formats_converted_to_png_inside_docx(self):
        from PIL import Image

        for fmt, ext in [("BMP", "bmp"), ("GIF", "gif"), ("WEBP", "webp"), ("TIFF", "tif")]:
            with self.subTest(fmt=fmt):
                data = make_image_bytes(fmt, (40, 20))
                out, _ = convert_bytes(f"pic.{ext}", data, "docx")
                xml = docx_xml(out)
                # 40x20 px -> 30x15 pt -> 381000x190500 EMU.
                self.assertIn('cx="381000"', xml)
                self.assertIn('cy="190500"', xml)
                z = zipfile.ZipFile(io.BytesIO(out))
                media = [n for n in z.namelist() if n.startswith("word/media/")]
                self.assertEqual(media, ["word/media/image1.png"])
                embedded = z.read(media[0])
                self.assertTrue(embedded.startswith(b"\x89PNG\r\n\x1a\n"))
                with Image.open(io.BytesIO(embedded)) as im:
                    self.assertEqual(im.size, (40, 20))
                    self.assertEqual(im.format, "PNG")

    def test_rgba_transparency_preserved_as_png(self):
        data = make_image_bytes("WEBP", (20, 10), mode="RGBA", color=(255, 0, 0, 128))
        out, _ = convert_bytes("alpha.webp", data, "docx")
        z = zipfile.ZipFile(io.BytesIO(out))
        from PIL import Image

        with Image.open(io.BytesIO(z.read("word/media/image1.png"))) as im:
            self.assertEqual(im.mode, "RGBA")
            self.assertEqual(im.getpixel((0, 0))[3], 128)

    def test_large_images_scaled_to_fit_page(self):
        wide = make_image_bytes("PNG", (1200, 600))
        xml = docx_xml(convert_bytes("wide.png", wide, "docx")[0])
        # 900x450 pt -> scaled to 468x234 pt -> 5943600x2971800 EMU.
        self.assertIn('cx="5943600"', xml)
        self.assertIn('cy="2971800"', xml)
        tall = make_image_bytes("PNG", (500, 2000))
        xml = docx_xml(convert_bytes("tall.png", tall, "docx")[0])
        # 375x1500 pt -> scaled to 162x648 pt -> 2057400x8229600 EMU.
        self.assertIn('cx="2057400"', xml)
        self.assertIn('cy="8229600"', xml)

    def test_exif_orientation_swaps_display_dimensions(self):
        jpg = make_image_bytes("JPEG", (80, 40), exif={274: 6})
        out, _ = convert_bytes("rotated.jpg", jpg, "docx")
        xml = docx_xml(out)
        # Rotated 90 degrees: displays as 40x80 px -> 30x60 pt.
        self.assertIn('cx="381000"', xml)
        self.assertIn('cy="762000"', xml)
        z = zipfile.ZipFile(io.BytesIO(out))
        self.assertEqual(z.read("word/media/image1.jpg"), jpg)

    def test_image_detection_and_validation(self):
        from uce.detect import detect_format, validate_target_format

        png = make_image_bytes("PNG", (4, 4))
        jpg = make_image_bytes("JPEG", (4, 4))
        tif = make_image_bytes("TIFF", (4, 4))
        webp = make_image_bytes("WEBP", (4, 4))
        self.assertEqual(detect_format("a.png", png), "png")
        self.assertEqual(detect_format("a.jpeg", jpg), "jpg")
        self.assertEqual(detect_format("a.tif", tif), "tiff")
        self.assertEqual(detect_format("a.webp", webp), "webp")
        with self.assertRaises(ValueError):
            detect_format("a.png", b"not an image")
        with self.assertRaises(ValueError):
            detect_format("a.txt", png)
        with self.assertRaises(ValueError):
            validate_target_format("png")
        with self.assertRaises(ValueError):
            convert_bytes("broken.png", b"\x89PNG\r\n\x1a\n" + b"garbage", "docx")

    def test_image_to_other_targets_degrades_gracefully(self):
        png = make_image_bytes("PNG", (10, 10))
        txt, _ = convert_bytes("dot.png", png, "txt")
        self.assertIn("[Image: image.png]", txt.decode())
        html, _ = convert_bytes("dot.png", png, "html")
        self.assertIn("data:image/png;base64,", html.decode())


class TestHtmlFormatting(unittest.TestCase):
    def test_html_table_color_alignment_line_height(self):
        html = (
            "<html><body>"
            '<table><tr><th>Name</th><th>Value</th></tr>'
            "<tr><td>one</td><td>2</td></tr>"
            "</table>"
            '<p style="text-align: center; color: red; line-height: 2">Centered red text</p>'
            "</body></html>"
        )
        out, _ = convert_bytes("in.html", html.encode(), "docx")
        xml = docx_xml(out)
        # Table preserved.
        self.assertIn("<w:tbl>", xml)
        self.assertIn("<w:tr>", xml)
        self.assertIn("<w:tc>", xml)
        # Color from CSS name.
        self.assertIn('<w:color w:val="FF0000"/>', xml)
        # Alignment from text-align.
        self.assertIn('<w:jc w:val="center"/>', xml)
        # line-height: 2 -> multiple of 12pt (2 * 240 = 480).
        self.assertIn('w:line="480"', xml)
        self.assertIn('w:lineRule="auto"', xml)

    def test_html_table_cell_content(self):
        html = "<table><tr><td>cell A</td><td>cell B</td></tr></table>"
        out, _ = convert_bytes("in.html", html.encode(), "docx")
        xml = docx_xml(out)
        self.assertIn("cell A", xml)
        self.assertIn("cell B", xml)


class TestDocxSourceFormatting(unittest.TestCase):
    def test_docx_source_color_size_alignment_spacing(self):
        doc = Document(
            blocks=[
                Block(
                    kind="paragraph",
                    runs=[TextRun(text="Hi", bold=True, color="FF0000", font_size=14.0)],
                    alignment="center",
                    leading=24.0,
                    spacing_before=6.0,
                    spacing_after=12.0,
                )
            ]
        )
        data = write_docx(doc)
        back = parse_docx(data)
        self.assertEqual(len(back.blocks), 1)
        b = back.blocks[0]
        self.assertEqual(b.alignment, "center")
        self.assertEqual(b.leading, 24.0)
        self.assertEqual(b.spacing_before, 6.0)
        self.assertEqual(b.spacing_after, 12.0)
        self.assertEqual(b.runs[0].color, "FF0000")
        self.assertEqual(b.runs[0].font_size, 14.0)
        self.assertTrue(b.runs[0].bold)

    def test_docx_source_line_spacing_multiple(self):
        doc = Document(
            blocks=[
                Block(
                    kind="paragraph",
                    runs=[TextRun(text="A")],
                    line_spacing=1.5,
                )
            ]
        )
        data = write_docx(doc)
        back = parse_docx(data)
        b = back.blocks[0]
        self.assertEqual(b.line_spacing, 1.5)

    def test_docx_table_cell_shading_roundtrip(self):
        doc = Document(
            blocks=[
                Block(
                    kind="table",
                    rows=[
                        TableRow(
                            cells=[
                                TableCell(runs=[TextRun(text="H")], shading="1F4E79"),
                                TableCell(runs=[TextRun(text="x")]),
                            ]
                        )
                    ],
                )
            ]
        )
        data = write_docx(doc)
        xml = docx_xml(data)
        self.assertIn('<w:shd w:val="clear" w:color="auto" w:fill="1F4E79"/>', xml)
        back = parse_docx(data)
        cells = back.blocks[0].rows[0].cells
        self.assertEqual(cells[0].shading, "1F4E79")
        self.assertIsNone(cells[1].shading)

    def test_docx_table_formatting_roundtrip(self):
        doc = Document(
            blocks=[
                Block(
                    kind="table",
                    alignment="center",
                    column_widths=[100.0, 200.0],
                    rows=[
                        TableRow(
                            height=24.0,
                            cells=[
                                TableCell(
                                    runs=[TextRun(text="A")],
                                    shading="1F4E79",
                                    alignment="center",
                                    vertical_alignment="center",
                                ),
                                TableCell(
                                    runs=[TextRun(text="B")],
                                    alignment="right",
                                    vertical_alignment="bottom",
                                ),
                            ],
                        )
                    ],
                )
            ]
        )
        data = write_docx(doc)
        xml = docx_xml(data)
        self.assertIn('<w:tblW w:w="6000" w:type="dxa"/>', xml)
        self.assertIn('<w:jc w:val="center"/><w:tblBorders>', xml)
        self.assertIn('<w:gridCol w:w="2000"/><w:gridCol w:w="4000"/>', xml)
        self.assertIn('<w:tblLayout w:type="fixed"/>', xml)
        self.assertIn('<w:trHeight w:val="480" w:hRule="atLeast"/>', xml)
        self.assertIn('<w:vAlign w:val="center"/>', xml)
        self.assertIn('<w:vAlign w:val="bottom"/>', xml)
        self.assertIn('<w:pStyle w:val="Normal"/><w:jc w:val="center"/></w:pPr>', xml)
        self.assertIn('<w:pStyle w:val="Normal"/><w:jc w:val="right"/></w:pPr>', xml)
        back = parse_docx(data)
        block = back.blocks[0]
        self.assertEqual(block.alignment, "center")
        self.assertEqual(block.column_widths, [100.0, 200.0])
        self.assertEqual(block.rows[0].height, 24.0)
        self.assertEqual(block.rows[0].cells[0].alignment, "center")
        self.assertEqual(block.rows[0].cells[0].vertical_alignment, "center")
        self.assertEqual(block.rows[0].cells[1].alignment, "right")
        self.assertEqual(block.rows[0].cells[1].vertical_alignment, "bottom")

    def test_docx_illegal_xml_chars_sanitized(self):
        # pdfium can emit control chars (e.g. \x02) for unmapped glyphs; the
        # DOCX XML must stay well-formed or Word refuses to open the file.
        doc = Document(
            blocks=[
                Block(
                    kind="paragraph",
                    runs=[TextRun(text="A\x02B\x00C\x0bD")],
                ),
                Block(
                    kind="table",
                    rows=[
                        TableRow(
                            cells=[
                                TableCell(runs=[TextRun(text="x\x02y")]),
                                TableCell(runs=[TextRun(text="z\x1f")]),
                            ]
                        )
                    ],
                ),
            ]
        )
        data = write_docx(doc)
        z = zipfile.ZipFile(io.BytesIO(data))
        illegal = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
        for name in z.namelist():
            if name.endswith(".xml") or name.endswith(".rels"):
                text = z.read(name).decode("utf-8")
                self.assertIsNone(illegal.search(text), name)
                ET.fromstring(text.encode("utf-8"))
        xml = z.read("word/document.xml").decode("utf-8")
        self.assertIn("ABCD", xml)
        self.assertIn("xy", xml)
        self.assertIn("z", xml)
        # A table at the very end of the body must be followed by a paragraph.
        self.assertNotIn("</w:tbl><w:sectPr>", xml)
        self.assertIn("</w:tbl><w:p>", xml)

    def test_empty_document_has_paragraph(self):
        data = write_docx(Document(blocks=[]))
        xml = docx_xml(data)
        ET.fromstring(xml.encode("utf-8"))
        self.assertIn("<w:p>", xml)

    def test_pdf_clean_text_strips_control_chars(self):
        from uce.parsers.pdf_pdfium import _clean_text

        self.assertEqual(_clean_text("\x02"), "")
        self.assertEqual(_clean_text("left\x02"), "left")
        self.assertEqual(_clean_text("a\x02b"), "ab")
        self.assertEqual(_clean_text("decision\ufffdmaking"), "decision-making")
        self.assertEqual(_clean_text("line\x02\nnext"), "line\nnext")


    def test_pdf_stream_with_dict_prefix(self):
        # Content streams may start with non-text dicts, e.g.
        # /Artifact << /Attached [/Bottom] >> BDC q ... BT ... Tj
        content = (
            b"/Artifact << /Attached [/Bottom] /Type /Pagination >> BDC q "
            b"BT /F1 12 Tf 72 700 Td (Hello) Tj ET Q"
        )
        pdf = make_pdf(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertIn("Hello", xml)

    def test_pdf_vector_table(self):
        content = (
            b"0 0 0 rg "
            b"0 700 612 0.8 re f 0 670 612 0.8 re f 0 640 612 0.8 re f "
            b"0 640 0.8 60 re f 200 640 0.8 60 re f 611.2 640 0.8 60 re f "
            b"BT /F1 12 Tf 72 690 Td (A) Tj 0 -30 Td (B) Tj 130 30 Td (C) Tj ET"
        )
        pdf = make_pdf(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        # Table block emitted with rows/cells.
        self.assertIn("<w:tbl>", xml)
        self.assertIn("<w:tr>", xml)
        self.assertIn("<w:tc>", xml)
        # The text items are assigned to table cells.
        for text in ("A", "B", "C"):
            self.assertIn(text, xml)

    def test_pdf_table_cell_shading(self):
        content = (
            b"0 0 1 rg 0 680 612 20 re f "
            b"0 0 0 rg "
            b"0 700 612 0.8 re f 0 680 612 0.8 re f 0 660 612 0.8 re f "
            b"0 660 0.8 40 re f 200 660 0.8 40 re f 611.2 660 0.8 40 re f "
            b"BT /F1 12 Tf 72 686 Td (H1) Tj 140 0 Td (H2) Tj -140 -20 Td (A) Tj 140 0 Td (B) Tj ET"
        )
        pdf = make_pdf(content)
        out, _ = convert_bytes("in.pdf", pdf, "docx")
        xml = docx_xml(out)
        self.assertIn("<w:tbl>", xml)
        # Header cells have a blue fill behind white/black text -> w:shd.
        self.assertIn('<w:shd w:val="clear" w:color="auto" w:fill="0000FF"/>', xml)
        # Only the two header cells are shaded (data cells are white).
        self.assertEqual(xml.count("<w:shd "), 2)
        for text in ("H1", "H2", "A", "B"):
            self.assertIn(text, xml)


if __name__ == "__main__":
    unittest.main()
