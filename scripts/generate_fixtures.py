from pathlib import Path

import pymupdf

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


if __name__ == "__main__":
    main()
