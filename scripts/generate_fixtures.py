from io import BytesIO
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw, ImageFilter

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "documents"

DOCUMENTS = {
    "gst_certificate.pdf": (
        "GST Registration Certificate",
        "Legal name: Example Private Limited\nGSTIN: 27ABCDE1234F1Z5",
    ),
    "pan_document.pdf": ("PAN Document\nLegal name: Example Private Limited\nPAN: ABCDE1234F",),
    "bank_proof.pdf": (
        "Bank Account Ownership Proof\nAccount holder: Example Private Limited"
        "\nAccount number: 000123456\nIFSC: ABCD0123A56",
    ),
    "bank_proof_other_owner.pdf": (
        "Bank Account Ownership Proof\nAccount holder: Unrelated Trading Limited"
        "\nAccount number: 000123456\nIFSC: ABCD0123A56",
    ),
    "horizon_gst_certificate.pdf": (
        "GST Registration Certificate\nLegal name: Horizon Supplies Private Limited\nGSTIN: 29KLMNO5678P1Z2",
    ),
    "horizon_pan_document.pdf": (
        "PAN Document\nLegal name: Horizon Supplies Private Limited\nPAN: KLMNO5678P",
    ),
    "horizon_bank_proof.pdf": (
        "Bank Account Ownership Proof\nAccount holder: Horizon Supplies Private Limited"
        "\nAccount number: 000456789\nIFSC: HDFC0001234",
    ),
    "no_text.pdf": ("",),
}


def main() -> None:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    for filename, pages in DOCUMENTS.items():
        with pymupdf.open() as pdf:
            for text in pages:
                page = pdf.new_page()
                if text:
                    page.insert_text((72, 72), f"SYNTHETIC TEST DOCUMENT\n{text}")
            pdf.save(FIXTURE_DIR / filename, no_new_id=True)

    scanned = Image.new("RGB", (1600, 900), "white")
    ImageDraw.Draw(scanned).multiline_text(
        (80, 80),
        "SYNTHETIC SCANNED DOCUMENT\nGST Registration Certificate\n"
        "Legal name: Example Private Limited\nGSTIN: 27ABCDE1234F1Z5",
        fill="black", spacing=18,
    )
    image_bytes = BytesIO()
    scanned.save(image_bytes, format="PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=800, height=450)
        page.insert_image(page.rect, stream=image_bytes.getvalue())
        pdf.save(FIXTURE_DIR / "scanned_gst_certificate.pdf", no_new_id=True)

    degraded = Image.new("RGB", (1200, 680), (226, 226, 222))
    draw = ImageDraw.Draw(degraded)
    draw.multiline_text(
        (72, 72),
        "SYNTHETIC DEGRADED SCAN - DEMO ONLY\n"
        "GST Registration Certificate\n"
        "Legal name: Example Private Limited\n"
        "GSTIN: 27ABCDE1234F1Z5",
        fill=(95, 95, 95), spacing=14,
    )
    for x in range(60, 1080, 42):
        draw.line((x, 60, x + 28, 360), fill=(175, 175, 175), width=2)
    degraded = degraded.filter(ImageFilter.GaussianBlur(radius=2.1))
    degraded_bytes = BytesIO()
    degraded.save(degraded_bytes, format="PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=800, height=450)
        page.insert_image(page.rect, stream=degraded_bytes.getvalue())
        pdf.save(FIXTURE_DIR / "degraded_gst_scan.pdf", no_new_id=True)

    unreadable = Image.new("RGB", (800, 450), "white")
    unreadable_bytes = BytesIO()
    unreadable.save(unreadable_bytes, format="PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=800, height=450)
        page.insert_image(page.rect, stream=unreadable_bytes.getvalue())
        pdf.save(FIXTURE_DIR / "unreadable_scan.pdf", no_new_id=True)


if __name__ == "__main__":
    main()
