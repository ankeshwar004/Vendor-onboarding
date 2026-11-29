from pathlib import Path
from io import BytesIO

import pymupdf
from PIL import Image, ImageDraw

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

    unreadable = Image.new("RGB", (800, 450), "white")
    unreadable_bytes = BytesIO()
    unreadable.save(unreadable_bytes, format="PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=800, height=450)
        page.insert_image(page.rect, stream=unreadable_bytes.getvalue())
        pdf.save(FIXTURE_DIR / "unreadable_scan.pdf", no_new_id=True)


if __name__ == "__main__":
    main()
