import json
import logging
import re
from importlib.resources import files
from time import sleep
from uuid import UUID

import httpx

from src.models.schemas import DocumentExtraction, DocumentExtractionFields, DocumentType, ExtractedValue
from src.services.document import PDFReadError, read_pdf_pages
from src.services.validation import valid_account, valid_gstin, valid_ifsc, valid_pan
from src.settings import OpenRouterSettings, Policy

_URL = "https://openrouter.ai/api/v1/chat/completions"
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
_FIELD_NAMES = (
    "legal_name", "pan", "gstin", "account_holder_name", "account_number", "ifsc",
)
_LOGGER = logging.getLogger(__name__)


def _strict_schema() -> dict:
    schema = DocumentExtractionFields.model_json_schema()

    def require_properties(node: dict) -> None:
        node.pop("default", None)
        if "properties" in node:
            node["required"] = list(node["properties"])
        for value in node.values():
            if isinstance(value, dict):
                require_properties(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        require_properties(item)

    require_properties(schema)
    return schema


def _failure(document_id: UUID, code: str) -> DocumentExtraction:
    _LOGGER.warning("event=DOCUMENT_EXTRACTION_FAILED document_id=%s code=%s", document_id, code)
    return DocumentExtraction(
        document_id=document_id, classified_type=DocumentType.UNKNOWN,
        classification_confidence=0, warnings=[code],
    )


def _has_source(field: ExtractedValue, pages: dict[int, str]) -> bool:
    if field.value is None or field.evidence is None:
        return False
    value = " ".join(field.value.split())
    excerpt = " ".join(field.evidence.excerpt.split())
    page = " ".join(pages.get(field.evidence.page_number, "").split())
    return bool(
        value and excerpt and excerpt in page
        and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", excerpt)
        and re.search(rf"(?<!\w){re.escape(excerpt)}(?!\w)", page)
    )


def _verify_evidence(
    result: DocumentExtractionFields, document_id: UUID, pages: dict[int, str], policy: Policy,
) -> DocumentExtraction:
    validators = {
        "pan": valid_pan, "gstin": valid_gstin, "ifsc": valid_ifsc,
        "account_number": lambda value: valid_account(value, policy),
    }
    verified: dict[str, ExtractedValue | None] = {}
    warnings = []
    for name in _FIELD_NAMES:
        field = getattr(result, name)
        verified[name] = None
        if field is None or field.value is None or result.classified_type == DocumentType.UNKNOWN:
            continue
        if not _has_source(field, pages):
            warnings.append(f"EVIDENCE_UNVERIFIED:{name}")
        elif name in validators and not validators[name](field.value):
            warnings.append(f"INVALID_EXTRACTED_FORMAT:{name}")
        else:
            verified[name] = field
    return DocumentExtraction(
        document_id=document_id, classified_type=result.classified_type,
        classification_confidence=result.classification_confidence,
        warnings=warnings, **verified,
    )


def _parse_response(response: httpx.Response) -> DocumentExtractionFields:
    choice = response.json()["choices"][0]
    message = choice["message"]
    if choice["finish_reason"] != "stop" or message.get("refusal"):
        raise ValueError("Incomplete extraction response")
    return DocumentExtractionFields.model_validate_json(message["content"], strict=True)


def _request_extraction(
    client: httpx.Client, pages: dict[int, str], document_id: UUID,
    expected_type: DocumentType, settings: OpenRouterSettings, policy: Policy,
) -> DocumentExtraction:
    prompt = files("src").joinpath("prompts", "document_extract.txt").read_text(encoding="utf-8")
    payload = {
        "model": settings.model.strip(),
        "provider": {"require_parameters": True},
        "max_tokens": 2000,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps({
                "expected_slot": expected_type.value,
                "pages": [{"page_number": number, "text": text} for number, text in pages.items()],
            }, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "vendor_document", "strict": True, "schema": _strict_schema(),
        }},
    }
    for attempt in range(2):
        try:
            response = client.post(
                _URL, json=payload, follow_redirects=False,
                headers={"Authorization": f"Bearer {settings.api_key.get_secret_value().strip()}"},
                timeout=settings.timeout_seconds,
            )
            if response.status_code in _RETRYABLE_STATUS:
                code = "OPENROUTER_UNAVAILABLE"
            elif not response.is_success:
                return _failure(document_id, "OPENROUTER_REQUEST_REJECTED")
            else:
                result = _parse_response(response)
                return _verify_evidence(result, document_id, pages, policy)
        except httpx.TimeoutException:
            code = "OPENROUTER_TIMEOUT"
        except httpx.TransportError:
            code = "OPENROUTER_UNAVAILABLE"
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            code = "OPENROUTER_INVALID_OUTPUT"
        if attempt == 0:
            sleep(0.25)
    return _failure(document_id, code)


def extract_document(
    data: bytes, document_id: UUID, expected_type: DocumentType,
    settings: OpenRouterSettings, policy: Policy, *, client: httpx.Client | None = None,
) -> DocumentExtraction:
    """Read a PDF and extract only fields supported by its source pages."""
    try:
        pages = read_pdf_pages(data, policy)
    except PDFReadError as exc:
        return _failure(document_id, str(exc))
    if not settings.configured:
        return _failure(document_id, "OPENROUTER_NOT_CONFIGURED")
    if client is not None:
        return _request_extraction(client, pages, document_id, expected_type, settings, policy)
    with httpx.Client() as owned_client:
        return _request_extraction(owned_client, pages, document_id, expected_type, settings, policy)
