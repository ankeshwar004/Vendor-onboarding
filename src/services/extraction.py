import json
import logging
import re

from pathlib import Path
from time import sleep
from uuid import UUID

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI
from langsmith import tracing_context
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAIError

from src.models.schemas import DocumentExtraction, DocumentExtractionFields, DocumentType, ExtractedValue
from src.services.document import PDFReadError, read_pdf_pages
from src.services.validation import valid_account, valid_gstin, valid_ifsc, valid_pan
from src.settings import OpenRouterSettings, Policy

_BASE_URL = "https://openrouter.ai/api/v1"
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
_FIELD_NAMES = (
    "legal_name", "pan", "gstin", "account_holder_name", "account_number", "ifsc",
)
_LOGGER = logging.getLogger(__name__)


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


class DocumentExtractor:
    """Reuse one structured-output model for all documents in a workflow."""

    def __init__(
        self, settings: OpenRouterSettings, policy: Policy, *,
        runnable: Runnable | None = None,
    ) -> None:
        self.policy = policy
        self._prompt = (Path(__file__).resolve().parents[1] / "prompts"/ "document_extract.txt").read_text(encoding="utf-8")
        self._runnable = runnable
        if self._runnable is None and settings.configured:
            model = ChatOpenAI(
                model=settings.model.strip(),
                api_key=settings.api_key.get_secret_value().strip(),
                base_url=_BASE_URL,
                use_responses_api=False,
                timeout=settings.timeout_seconds,
                max_tokens=2000,
                # Keep one shared retry budget for transport and parsing failures.
                max_retries=0,
                extra_body={"provider": {"require_parameters": True}},
            )
            self._runnable = model.with_structured_output(
                DocumentExtractionFields, method="json_schema", strict=True, include_raw=True,
            )

    def extract_document(
        self, data: bytes, document_id: UUID, expected_type: DocumentType,
    ) -> DocumentExtraction:
        try:
            pages = read_pdf_pages(data, self.policy)
        except PDFReadError as exc:
            return _failure(document_id, str(exc))
        if self._runnable is None:
            return _failure(document_id, "OPENROUTER_NOT_CONFIGURED")

        messages = [
            SystemMessage(content=self._prompt),
            HumanMessage(content=json.dumps({
                "expected_slot": expected_type.value,
                "pages": [{"page_number": number, "text": text} for number, text in pages.items()],
            }, ensure_ascii=False)),
        ]
        for attempt in range(2):
            try:
                # Prompts and model outputs can contain sensitive document data.
                with tracing_context(enabled=False):
                    response = self._runnable.invoke(messages)
            except APITimeoutError:
                code = "OPENROUTER_TIMEOUT"
            except APIConnectionError:
                code = "OPENROUTER_UNAVAILABLE"
            except APIStatusError as exc:
                if exc.status_code not in _RETRYABLE_STATUS:
                    return _failure(document_id, "OPENROUTER_REQUEST_REJECTED")
                code = "OPENROUTER_UNAVAILABLE"
            except (OpenAIError, ValueError, TypeError, AttributeError, KeyError, IndexError):
                # The SDK may reject incomplete or malformed responses before returning a raw message.
                code = "OPENROUTER_INVALID_OUTPUT"
            else:
                raw = response.get("raw")
                parsed = response.get("parsed")
                if (
                    isinstance(raw, AIMessage)
                    and raw.response_metadata.get("finish_reason") == "stop"
                    and not raw.additional_kwargs.get("refusal")
                    and response.get("parsing_error") is None
                    and isinstance(parsed, DocumentExtractionFields)
                ):
                    return self._verify_evidence(parsed, document_id, pages)
                code = "OPENROUTER_INVALID_OUTPUT"
            if attempt == 0:
                sleep(0.25)
        return _failure(document_id, code)

    def _verify_evidence(
        self, result: DocumentExtractionFields, document_id: UUID, pages: dict[int, str],
    ) -> DocumentExtraction:
        validators = {
            "pan": valid_pan, "gstin": valid_gstin, "ifsc": valid_ifsc,
            "account_number": lambda value: valid_account(value, self.policy),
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
