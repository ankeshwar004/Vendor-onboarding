import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from src.models.schemas import DocumentType
from src.services.document import PDFReadError, read_pdf_pages
from src.services.extraction import extract_document
from src.settings import OpenRouterSettings, load_policy

FIXTURES = Path(__file__).parent / "fixtures" / "documents"
GSTIN = "27ABCDE1234F1Z5"


def _fixture(name="gst_certificate.pdf"):
    return (FIXTURES / name).read_bytes()


def _field(value=GSTIN, page=2, excerpt=f"GSTIN: {GSTIN}"):
    return {"value": value, "confidence": 0.99, "evidence": {"page_number": page, "excerpt": excerpt}}


def _response(**fields):
    data = {"classified_type": "GST_CERTIFICATE", "classification_confidence": 0.99, **fields}
    return httpx.Response(200, json={"choices": [{
        "finish_reason": "stop", "message": {"content": json.dumps(data)},
    }]})


@pytest.fixture
def mocked_extract(monkeypatch):
    monkeypatch.setattr("src.services.extraction.sleep", lambda seconds: None)

    def run(handler, data=None, settings=None):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            return extract_document(
                _fixture() if data is None else data, uuid4(), DocumentType.GST_CERTIFICATE,
                settings or OpenRouterSettings(api_key="synthetic-api-key", model="test/model", _env_file=None),
                load_policy(), client=client,
            )
    return run


def test_pdf_preserves_source_page_numbers():
    pages = read_pdf_pages(_fixture(), load_policy())
    assert list(pages) == [1, 2]
    assert "GST Registration Certificate" in pages[1]
    assert GSTIN not in pages[1]
    assert GSTIN in pages[2]


@pytest.mark.parametrize(("limit", "code"), [
    ("max_pdf_bytes", "PDF_SIZE_LIMIT"),
    ("max_pdf_pages", "PDF_PAGE_LIMIT"),
    ("max_pdf_text_chars", "PDF_TEXT_LIMIT"),
])
def test_pdf_limits(limit, code):
    with pytest.raises(PDFReadError, match=code):
        read_pdf_pages(_fixture(), load_policy().model_copy(update={limit: 1}))


def test_http_request_and_structured_result(mocked_extract):
    def respond(request):
        assert request.url == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer synthetic-api-key"
        assert request.extensions["timeout"]["read"] > 0
        payload = json.loads(request.content)
        assert payload["model"] == "test/model"
        assert payload["provider"]["require_parameters"]
        schema = payload["response_format"]["json_schema"]["schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        assert "document_id" not in schema["properties"]
        pages = json.loads(payload["messages"][1]["content"])["pages"]
        assert pages[1]["page_number"] == 2 and GSTIN in pages[1]["text"]
        return _response(gstin=_field(), legal_name=None)

    result = mocked_extract(respond)
    assert result.classified_type == DocumentType.GST_CERTIFICATE
    assert result.gstin.value == GSTIN
    assert result.gstin.evidence.page_number == 2
    assert result.legal_name is None and result.pan is None


@pytest.mark.parametrize("field", [
    _field(page=1),
    _field(page=3),
    _field(excerpt="invented excerpt"),
    _field(value=GSTIN[:-1]),
    _field(value="27AAAAA1234A1Z5"),
    _field(excerpt=" "),
])
def test_unverified_fields_are_null(mocked_extract, field):
    result = mocked_extract(lambda request: _response(gstin=field))
    assert result.gstin is None
    assert result.warnings == ["EVIDENCE_UNVERIFIED:gstin"]


def test_invalid_identifier_with_genuine_evidence_is_null(mocked_extract):
    field = _field(value="Example Private Limited", excerpt="Legal name: Example Private Limited")
    result = mocked_extract(lambda request: _response(pan=field))
    assert result.pan is None
    assert result.warnings == ["INVALID_EXTRACTED_FORMAT:pan"]


@pytest.mark.parametrize(("data", "code"), [
    (b"not a PDF", "PDF_INVALID"),
    (b"%PDF-broken", "PDF_INVALID"),
    (_fixture("no_text.pdf"), "PDF_NO_TEXT"),
])
def test_unreadable_pdf_never_calls_provider(mocked_extract, data, code):
    result = mocked_extract(lambda request: pytest.fail("Unexpected HTTP call"), data)
    assert result.classified_type == DocumentType.UNKNOWN
    assert result.gstin is None
    assert result.warnings == [code]


@pytest.mark.parametrize(("mode", "expected_attempts", "code"), [
    ("timeout", 2, "OPENROUTER_TIMEOUT"),
    ("rate_limit", 2, "OPENROUTER_UNAVAILABLE"),
    ("bad_json", 2, "OPENROUTER_INVALID_OUTPUT"),
    ("schema", 2, "OPENROUTER_INVALID_OUTPUT"),
    ("unauthorized", 1, "OPENROUTER_REQUEST_REJECTED"),
])
def test_bounded_failures(mocked_extract, caplog, mode, expected_attempts, code):
    attempts = 0

    def respond(request):
        nonlocal attempts
        attempts += 1
        if mode == "timeout":
            raise httpx.ReadTimeout(f"private content: {GSTIN}", request=request)
        if mode == "rate_limit":
            return httpx.Response(429)
        if mode == "unauthorized":
            return httpx.Response(401)
        if mode == "bad_json":
            return httpx.Response(200, text="not json")
        return _response(gstin=_field(), classification_confidence=2)

    result = mocked_extract(respond)
    assert attempts == expected_attempts
    assert result.classified_type == DocumentType.UNKNOWN
    assert result.gstin is None
    assert result.warnings == [code]
    assert code in caplog.text
    assert GSTIN not in caplog.text
    assert "synthetic-api-key" not in caplog.text


def test_transient_failure_can_recover(mocked_extract):
    responses = iter([httpx.Response(503), _response(gstin=_field())])
    assert mocked_extract(lambda request: next(responses)).gstin.value == GSTIN


def test_missing_configuration_is_controlled(mocked_extract):
    settings = OpenRouterSettings(api_key=None, model="", _env_file=None)
    result = mocked_extract(lambda request: pytest.fail("Unexpected HTTP call"), settings=settings)
    assert result.warnings == ["OPENROUTER_NOT_CONFIGURED"]
    assert result.gstin is None


@pytest.mark.skipif(os.getenv("RUN_LIVE_OPENROUTER") != "1", reason="Opt-in live OpenRouter test")
def test_live_openrouter_gst():
    settings = OpenRouterSettings()
    assert settings.configured, "Set OPENROUTER_API_KEY and OPENROUTER_MODEL"
    result = extract_document(
        _fixture(), uuid4(), DocumentType.GST_CERTIFICATE, settings, load_policy(),
    )
    assert result.classified_type == DocumentType.GST_CERTIFICATE, result.warnings
    assert result.gstin is not None, result.warnings
    assert result.gstin.value == GSTIN
    assert result.gstin.evidence.page_number == 2
