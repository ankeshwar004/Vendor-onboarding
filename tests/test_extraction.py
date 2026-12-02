import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langchain_openai import ChatOpenAI

from src.models.schemas import (
    DocumentExtractionFields, DocumentType, EvidenceStatus, ExtractionSource,
)
from src.services.document import PDFReadError, read_pdf_pages, render_pdf_pages
from src.services.extraction import DocumentExtractor
from src.settings import OpenRouterSettings, VisionSettings, load_policy

FIXTURES = Path(__file__).parent / "fixtures" / "documents"
GSTIN = "27ABCDE1234F1Z5"


def _fixture(name="gst_certificate.pdf"):
    return (FIXTURES / name).read_bytes()


def _field(value=GSTIN, page=2, excerpt=f"GSTIN: {GSTIN}"):
    return {"value": value, "confidence": 0.99, "evidence": {"page_number": page, "excerpt": excerpt}}


def _response(*, finish_reason="stop", refusal=None, **fields):
    data = DocumentExtractionFields(
        classified_type=DocumentType.GST_CERTIFICATE, classification_confidence=0.99,
        legal_name=None, pan=None, gstin=None, account_holder_name=None, account_number=None, ifsc=None,
    ).model_dump(mode="json")
    data.update(fields)
    return httpx.Response(200, json={
        "id": "mock-completion", "object": "chat.completion", "created": 1, "model": "test/model",
        "choices": [{
            "index": 0, "finish_reason": finish_reason,
            "message": {"role": "assistant", "content": json.dumps(data), "refusal": refusal},
        }],
    })


@pytest.fixture
def mocked_extract(monkeypatch):
    monkeypatch.setattr("src.services.extraction.sleep", lambda seconds: None)

    def run(handler, data=None, settings=None):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            monkeypatch.setattr(
                "src.services.extraction.ChatOpenAI",
                lambda **kwargs: ChatOpenAI(http_client=client, **kwargs),
            )
            extractor = DocumentExtractor(
                settings or OpenRouterSettings(api_key="synthetic-api-key", model="test/model", _env_file=None),
                load_policy(),
            )
            return extractor.extract_document(
                _fixture() if data is None else data, uuid4(), DocumentType.GST_CERTIFICATE,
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
        structured = payload["response_format"]["json_schema"]
        assert payload["response_format"]["type"] == "json_schema"
        assert structured["strict"] is True
        schema = structured["schema"]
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
])
def test_unreadable_pdf_never_calls_provider(mocked_extract, data, code):
    result = mocked_extract(lambda request: pytest.fail("Unexpected HTTP call"), data)
    assert result.classified_type == DocumentType.UNKNOWN
    assert result.gstin is None
    assert result.warnings == [code]


def test_scanned_pdf_uses_local_ocr_and_preserves_page(monkeypatch):
    recognized = "GST Registration Certificate\nGSTIN: 27ABCDE1234F1Z5"
    calls = []

    def local_ocr(page, policy):
        calls.append((page.number, policy.ocr_confidence_threshold))
        return recognized

    monkeypatch.setattr("src.services.document._ocr_page", local_ocr)
    pages = read_pdf_pages(_fixture("scanned_gst_certificate.pdf"), load_policy())
    assert pages == {1: recognized}
    assert calls == [(0, 0.60)]


def test_unreadable_scan_is_controlled_pending_result(mocked_extract, monkeypatch):
    monkeypatch.setattr("src.services.document._ocr_page", lambda page, policy: "")
    result = mocked_extract(
        lambda request: pytest.fail("Unexpected HTTP call"),
        _fixture("unreadable_scan.pdf"),
    )
    assert result.classified_type == DocumentType.UNKNOWN
    assert result.warnings == ["PDF_OCR_LOW_CONFIDENCE"]


def test_missing_local_ocr_is_controlled(mocked_extract, monkeypatch):
    def unavailable(page, policy):
        raise PDFReadError("OCR_UNAVAILABLE")

    monkeypatch.setattr("src.services.document._ocr_page", unavailable)
    result = mocked_extract(
        lambda request: pytest.fail("Unexpected HTTP call"),
        _fixture("scanned_gst_certificate.pdf"),
    )
    assert result.warnings == ["OCR_UNAVAILABLE"]


@pytest.mark.parametrize(("mode", "expected_attempts", "code"), [
    ("timeout", 2, "OPENROUTER_TIMEOUT"),
    ("rate_limit", 2, "OPENROUTER_UNAVAILABLE"),
    ("bad_json", 2, "OPENROUTER_INVALID_OUTPUT"),
    ("schema", 2, "OPENROUTER_INVALID_OUTPUT"),
    ("coerced_confidence", 2, "OPENROUTER_INVALID_OUTPUT"),
    ("truncated", 2, "OPENROUTER_INVALID_OUTPUT"),
    ("refusal", 2, "OPENROUTER_INVALID_OUTPUT"),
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
        if mode == "coerced_confidence":
            return _response(gstin=_field(), classification_confidence="0.99")
        if mode == "truncated":
            return _response(gstin=_field(), finish_reason="length")
        if mode == "refusal":
            return _response(gstin=_field(), refusal="Refused")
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


def test_extractor_reuses_injected_runnable_and_prompt(monkeypatch):
    calls = []
    prompt_loads = []
    original_read_text = Path.read_text

    def read_text(path, *args, **kwargs):
        if path.name == "document_extract.txt":
            prompt_loads.append(path.name)
        return original_read_text(path, *args, **kwargs)

    def invoke(messages):
        calls.append(messages)
        parsed = DocumentExtractionFields(
            classified_type=DocumentType.GST_CERTIFICATE, classification_confidence=0.99,
            legal_name=None, pan=None, gstin=_field(), account_holder_name=None,
            account_number=None, ifsc=None,
        )
        return {
            "raw": AIMessage(content="", response_metadata={"finish_reason": "stop"}),
            "parsed": parsed, "parsing_error": None,
        }

    monkeypatch.setattr(Path, "read_text", read_text)
    extractor = DocumentExtractor(
        OpenRouterSettings(_env_file=None), load_policy(), runnable=RunnableLambda(invoke),
    )
    for slot in (DocumentType.GST_CERTIFICATE, DocumentType.PAN_DOCUMENT):
        document_id = uuid4()
        result = extractor.extract_document(_fixture(), document_id, slot)
        assert result.document_id == document_id
        assert result.gstin.value == GSTIN
        assert json.loads(calls[-1][1].content)["expected_slot"] == slot.value
    assert prompt_loads == ["document_extract.txt"]
    assert len(calls) == 2


def _runnable_response(**fields):
    values = {
        "legal_name": None, "pan": None, "gstin": None, "account_holder_name": None,
        "account_number": None, "ifsc": None,
    }
    values.update(fields)
    parsed = DocumentExtractionFields(
        classified_type=DocumentType.GST_CERTIFICATE,
        classification_confidence=0.99, **values,
    )
    return {
        "raw": AIMessage(content="", response_metadata={"finish_reason": "stop"}),
        "parsed": parsed, "parsing_error": None,
    }


def test_vision_escalation_preserves_conflicting_candidates_and_forces_unresolved():
    vision_calls = []
    text = RunnableLambda(lambda messages: _runnable_response(gstin=_field()))

    def vision(messages):
        vision_calls.append(messages)
        return _runnable_response(gstin=_field(value="27AAAAA1234A1Z5", excerpt="GSTIN: 27AAAAA1234A1Z5"))

    extractor = DocumentExtractor(
        OpenRouterSettings(_env_file=None), load_policy(), runnable=text,
        vision_settings=VisionSettings(
            enable_vision_llm=True, vision_llm_model="test/vision", vision_max_pages=1,
            _env_file=None,
        ),
        vision_runnable=RunnableLambda(vision),
    )
    result = extractor.extract_document(_fixture(), uuid4(), DocumentType.GST_CERTIFICATE)

    assert len(vision_calls) == 1
    image_parts = [
        part for part in vision_calls[0][1].content if part["type"] == "image_url"
    ]
    assert len(image_parts) == 1
    assert image_parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert result.gstin is None
    assert result.field_statuses["gstin"] == EvidenceStatus.CONFLICT
    assert "CONFLICT:gstin" in result.warnings
    assert {item.source for item in result.candidates if item.field_name == "gstin"} == {
        ExtractionSource.NATIVE_TEXT, ExtractionSource.VISION,
    }


def test_vision_only_mandatory_value_is_preserved_but_not_silently_verified():
    text = RunnableLambda(lambda messages: _runnable_response(gstin=_field()))
    legal_name = _field(value="Example Private Limited", excerpt="Legal name: Example Private Limited")
    vision = RunnableLambda(lambda messages: _runnable_response(legal_name=legal_name, gstin=_field()))
    extractor = DocumentExtractor(
        OpenRouterSettings(_env_file=None), load_policy(), runnable=text,
        vision_settings=VisionSettings(
            enable_vision_llm=True, vision_llm_model="test/vision", _env_file=None,
        ),
        vision_runnable=vision,
    )

    result = extractor.extract_document(_fixture(), uuid4(), DocumentType.GST_CERTIFICATE)

    assert result.gstin.value == GSTIN
    assert result.legal_name is None
    assert result.field_statuses["legal_name"] == EvidenceStatus.UNVERIFIED
    assert any(
        item.field_name == "legal_name" and item.source == ExtractionSource.VISION
        for item in result.candidates
    )


def test_rendered_vision_images_obey_page_and_byte_budget():
    images = render_pdf_pages(_fixture(), [2], dpi=100, max_image_bytes=200_000)
    assert list(images) == [2]
    assert images[2].startswith(b"\xff\xd8")
    assert len(images[2]) <= 200_000


@pytest.mark.skipif(os.getenv("RUN_LIVE_OPENROUTER") != "1", reason="Opt-in live OpenRouter test")
def test_live_openrouter_gst():
    settings = OpenRouterSettings()
    assert settings.configured, "Set OPENROUTER_API_KEY and OPENROUTER_MODEL"
    result = DocumentExtractor(settings, load_policy()).extract_document(
        _fixture(), uuid4(), DocumentType.GST_CERTIFICATE,
    )
    assert result.classified_type == DocumentType.GST_CERTIFICATE, result.warnings
    assert result.gstin is not None, result.warnings
    assert result.gstin.value == GSTIN
    assert result.gstin.evidence.page_number == 2
