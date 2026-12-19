from .text import write_txt
from .markdown import write_md
from .html_doc import write_html
from .rtf import write_rtf
from .docx import write_docx
from .pdf import write_pdf

WRITERS = {
    "txt": write_txt,
    "md": write_md,
    "html": write_html,
    "rtf": write_rtf,
    "docx": write_docx,
    "pdf": write_pdf,
}

__all__ = ["WRITERS", "write_txt", "write_md", "write_html", "write_rtf", "write_docx", "write_pdf"]
