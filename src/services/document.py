from io import BytesIO
from dataclasses import dataclass

import pymupdf
from PIL import Image

from src.settings import Policy


class PDFReadError(Exception):
    """An upload could not be read within the document policy limits."""


@dataclass(frozen=True)
class PDFPageContent:
    page_number: int
    text: str
    source: str
    ocr_confidence: float | None = None


@dataclass(frozen=True)
class OCRText:
    text: str
    confidence: float


def _ocr_page(page: pymupdf.Page, policy: Policy) -> OCRText:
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
    confidences: list[float] = []
    for index, raw_text in enumerate(data.get("text", [])):
        text = str(raw_text).strip()
        try:
            confidence = float(data["conf"][index]) / 100
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if confidence >= 0:
            confidences.append(confidence)
        if text and confidence >= policy.ocr_confidence_threshold:
            try:
                key = tuple(int(data[name][index]) for name in ("block_num", "par_num", "line_num"))
            except (KeyError, IndexError, TypeError, ValueError):
                key = (0, 0, index)
            lines.setdefault(key, []).append(text)
    return OCRText(
        text="\n".join(" ".join(words) for words in lines.values()),
        confidence=sum(confidences) / len(confidences) if confidences else 0.0,
    )


def analyze_pdf_pages(data: bytes, policy: Policy) -> list[PDFPageContent]:
    """Read pages and retain whether text came from the PDF layer or local OCR."""
    if len(data) > policy.max_pdf_bytes:
        raise PDFReadError("PDF_SIZE_LIMIT")
    if not data.startswith(b"%PDF-"):
        raise PDFReadError("PDF_INVALID")

    pages: list[PDFPageContent] = []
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
                source, confidence = "native_text", None
                if not text and page.get_images(full=True):
                    ocr_attempted = True
                    recognized = _ocr_page(page, policy)
                    if isinstance(recognized, str):  # Backwards-compatible test/adapter hook.
                        text, confidence = recognized.strip(), None
                    else:
                        text, confidence = recognized.text.strip(), recognized.confidence
                    source = "ocr"
                total_chars += len(text)
                if total_chars > policy.max_pdf_text_chars:
                    raise PDFReadError("PDF_TEXT_LIMIT")
                pages.append(PDFPageContent(page_number, text, source, confidence))
    except (RuntimeError, ValueError):
        raise PDFReadError("PDF_INVALID") from None

    if not any(page.text for page in pages):
        raise PDFReadError("PDF_OCR_LOW_CONFIDENCE" if ocr_attempted else "PDF_NO_TEXT")
    return pages


def read_pdf_pages(data: bytes, policy: Policy) -> dict[int, str]:
    """Extract text by one-based source page number, including blank pages."""
    return {page.page_number: page.text for page in analyze_pdf_pages(data, policy)}


def render_pdf_pages(
    data: bytes, page_numbers: list[int], *, dpi: int, max_image_bytes: int,
) -> dict[int, bytes]:
    """Render selected one-based pages to bounded JPEG payloads for vision requests."""
    rendered: dict[int, bytes] = {}
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            for page_number in page_numbers:
                if page_number < 1 or page_number > pdf.page_count:
                    continue
                pixmap = pdf[page_number - 1].get_pixmap(dpi=dpi, alpha=False)
                with Image.open(BytesIO(pixmap.tobytes("png"))) as source:
                    image = source.convert("RGB")
                    quality = 85
                    while True:
                        output = BytesIO()
                        image.save(output, format="JPEG", quality=quality, optimize=True)
                        payload = output.getvalue()
                        if len(payload) <= max_image_bytes:
                            rendered[page_number] = payload
                            break
                        if quality > 45:
                            quality -= 10
                        elif min(image.size) > 640:
                            image.thumbnail((int(image.width * 0.8), int(image.height * 0.8)))
                        else:
                            raise PDFReadError("VISION_IMAGE_SIZE_LIMIT")
    except (RuntimeError, ValueError, OSError):
        raise PDFReadError("PDF_RENDER_FAILED") from None
    return rendered
