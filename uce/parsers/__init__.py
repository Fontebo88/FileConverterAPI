from .text import parse_txt
from .markdown import parse_md
from .html_doc import parse_html
from .rtf import parse_rtf
from .docx import parse_docx
from .pdf import parse_pdf
from .image import parse_image

PARSERS = {
    "txt": parse_txt,
    "md": parse_md,
    "html": parse_html,
    "rtf": parse_rtf,
    "docx": parse_docx,
    "pdf": parse_pdf,
    "png": parse_image,
    "jpg": parse_image,
    "gif": parse_image,
    "bmp": parse_image,
    "webp": parse_image,
    "tiff": parse_image,
}

__all__ = [
    "PARSERS",
    "parse_txt",
    "parse_md",
    "parse_html",
    "parse_rtf",
    "parse_docx",
    "parse_pdf",
    "parse_image",
]
