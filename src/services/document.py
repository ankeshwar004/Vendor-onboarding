from io import BytesIO

import pymupdf
from PIL import Image

from src.settings import Policy


class PDFReadError(Exception):
    """An upload could not be read within the document policy limits."""


def _ocr_page(page: pymupdf.Page, policy: Policy) -> str:
    """Recognize one image-only page locally and keep only confident words."""
    try:
        import pytesseract
        from pytesseract import Output
    except ImportError:
        raise PDFReadError("OCR_UNAVAILABLE") from None

    pixmap = page.get_pixmap(dpi=policy.ocr_dpi, alpha=False)
    try:
        with Image.open(BytesIO(pixmap.tobytes("png"))) as image:
            data = pytesseract.image_to_data(image, output_type=Output.DICT, config="--psm 6")
    except (OSError, RuntimeError, pytesseract.TesseractError, pytesseract.TesseractNotFoundError):
        raise PDFReadError("OCR_UNAVAILABLE") from None

    lines: dict[tuple[int, int, int], list[str]] = {}
    for index, raw_text in enumerate(data.get("text", [])):
        text = str(raw_text).strip()
        try:
            confidence = float(data["conf"][index]) / 100
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if text and confidence >= policy.ocr_confidence_threshold:
            try:
                key = tuple(int(data[name][index]) for name in ("block_num", "par_num", "line_num"))
            except (KeyError, IndexError, TypeError, ValueError):
                key = (0, 0, index)
            lines.setdefault(key, []).append(text)
    return "\n".join(" ".join(words) for words in lines.values())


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
            ocr_attempted = False
            for page_number, page in enumerate(pdf, start=1):
                text = page.get_text("text", sort=True).strip()
                if not text and page.get_images(full=True):
                    ocr_attempted = True
                    text = _ocr_page(page, policy).strip()
                total_chars += len(text)
                if total_chars > policy.max_pdf_text_chars:
                    raise PDFReadError("PDF_TEXT_LIMIT")
                pages[page_number] = text
    except (RuntimeError, ValueError):
        raise PDFReadError("PDF_INVALID") from None

    if not any(pages.values()):
        raise PDFReadError("PDF_OCR_LOW_CONFIDENCE" if ocr_attempted else "PDF_NO_TEXT")
    return pages
