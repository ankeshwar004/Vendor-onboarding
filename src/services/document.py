import pymupdf

from src.settings import Policy


class PDFReadError(Exception):
    """An upload could not be read within the document policy limits."""
    super().__init__()


def read_pdf_pages(data: bytes, policy: Policy) -> dict[int, str]:
    """Extract text by one-based source page number, including blank pages."""
    if len(data) > policy.max_pdf_bytes:
        raise PDFReadError("PDF_SIZE_LIMIT")
    if not data.startswith(b"%PDF-"):
        raise PDFReadError("PDF_INVALID")

    pages: dict[int, str] = {}
    total_chars = 0
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise PDFReadError("PDF_ENCRYPTED")
            if pdf.page_count > policy.max_pdf_pages:
                raise PDFReadError("PDF_PAGE_LIMIT")
            for page_number, page in enumerate(pdf, start=1):
                text = page.get_text("text", sort=True).strip()
                total_chars += len(text)
                if total_chars > policy.max_pdf_text_chars:
                    raise PDFReadError("PDF_TEXT_LIMIT")
                pages[page_number] = text
    except (RuntimeError, ValueError):
        raise PDFReadError("PDF_INVALID") from None

    if not any(pages.values()):
        raise PDFReadError("PDF_NO_TEXT")
    return pages
