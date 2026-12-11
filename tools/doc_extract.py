"""Plain text out of an uploaded file. Pure code: .txt .md .pdf (text-based only) .docx."""
import io
from pathlib import PurePath

from core.errors import UnsupportedMedia

ALLOWED = {".txt", ".md", ".pdf", ".docx"}
MIN_PDF_CHARS = 50  # fewer characters than this in a whole PDF means a scan: there is no OCR here


def extract_text(filename: str, data: bytes) -> str:
    ext = PurePath(filename).suffix.lower()
    if ext not in ALLOWED:
        raise UnsupportedMedia(f"{ext or 'this file type'} is not supported; use .txt, .md, .pdf or .docx")
    try:
        if ext in (".txt", ".md"):
            return data.decode("utf-8")
        if ext == ".pdf":
            from pypdf import PdfReader
            text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
            if len(text.strip()) < MIN_PDF_CHARS:
                raise UnsupportedMedia("this PDF has no extractable text (a scan?); OCR is not supported")
            return text
        from docx import Document
        doc = Document(io.BytesIO(data))
        cells = [c.text for t in doc.tables for row in t.rows for c in row.cells]
        return "\n".join([p.text for p in doc.paragraphs] + cells)
    except UnsupportedMedia:
        raise
    except Exception as e:  # noqa: BLE001 - corrupt or mislabelled file: say so, without leaking parser internals
        raise UnsupportedMedia(f"could not read this {ext} file ({e.__class__.__name__})") from None
