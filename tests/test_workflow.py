import json
import os
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from dotenv import dotenv_values
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.database.repository import VendorRepository
from src.models.schemas import DocumentExtractionFields, DocumentType, UploadedDocument, VendorSubmissionInput
from src.models.state import WorkflowSubmission
from src.services.extraction import DocumentExtractor
from src.settings import OpenRouterSettings, Settings, load_policy
from src.workflow.graph import build_graph, run_submission
from src.workflow.nodes import UploadContext

_FIXTURES = Path(__file__).parent / "fixtures" / "documents"
_FILES = {
    DocumentType.GST_CERTIFICATE: "gst_certificate.pdf",
    DocumentType.PAN_DOCUMENT: "pan_document.pdf",
    DocumentType.BANK_PROOF: "bank_proof.pdf",
}
_NAME = "Example Private Limited"


@pytest.fixture(scope="module")
def database():
    values = dotenv_values(".env")
    url = os.getenv("TEST_DATABASE_URL") or values.get("TEST_DATABASE_URL")
    if not url and os.getenv("RUN_CONFIGURED_WORKFLOW_DB") == "1":
        url = os.getenv("DATABASE_URL") or values.get("DATABASE_URL")
    if not url:
        pytest.skip("No workflow test database configured")
    schema = sql.Identifier(f"workflow_test_{uuid4().hex}")

    class IsolatedPool(ConnectionPool):
        @contextmanager
        def connection(self, timeout=None):
            with super().connection(timeout=timeout) as conn:
                # Hosted endpoints may assign a different server session on each transaction.
                conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
                yield conn

    with psycopg.connect(url, autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            with IsolatedPool(
                url, min_size=1, max_size=1, timeout=8,
                kwargs={"row_factory": dict_row, "connect_timeout": 5}, open=False,
            ) as pool:
                with pool.connection() as conn:
                    VendorRepository(conn).initialize_schema()
                yield pool, Settings(database_url=url, app_hmac_secret="synthetic-test-key", _env_file=None)
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def _submission(*, unreadable=False, no_documents=False):
    form = VendorSubmissionInput(
        legal_name="Example Pvt. Ltd.", contact_name="Demo", contact_email="demo@example.com",
        contact_phone="+91 9876543210", pan="ABCDE1234F", gstin="27ABCDE1234F1Z5",
        bank_account_holder_name=_NAME, bank_account_number="000123456", ifsc="ABCD0123A56",
    )
    documents, pdfs = [], {}
    for slot, filename in ({} if no_documents else _FILES).items():
        data = (_FIXTURES / ("no_text.pdf" if unreadable and slot == DocumentType.PAN_DOCUMENT else filename)).read_bytes()
        document_id = uuid4()
        pdfs[document_id] = data
        documents.append(UploadedDocument(
            document_id=document_id, expected_type=slot, original_filename=filename,
            mime_type="application/pdf", byte_size=len(data), sha256=sha256(data).hexdigest(),
        ))
    return WorkflowSubmission(input=form, documents=documents), UploadContext(pdfs)


def _mock_extractor(settings, policy, seen):
    values = {
        "GST_CERTIFICATE": {"legal_name": _NAME, "gstin": "27ABCDE1234F1Z5"},
        "PAN_DOCUMENT": {"legal_name": _NAME, "pan": "ABCDE1234F"},
        "BANK_PROOF": {"account_holder_name": _NAME, "account_number": "000123456", "ifsc": "ABCD0123A56"},
    }

    def invoke(messages):
        slot = json.loads(messages[-1].content)["expected_slot"]
        seen.append(slot)
        fields = {
            key: {"value": value, "confidence": 1.0,
                  "evidence": {"page_number": 2 if slot == "GST_CERTIFICATE" else 1, "excerpt": value}}
            for key, value in values[slot].items()
        }
        return {
            "raw": AIMessage(content="", response_metadata={"finish_reason": "stop"}),
            "parsed": DocumentExtractionFields(classified_type=slot, classification_confidence=1.0, **fields),
            "parsing_error": None,
        }

    return DocumentExtractor(settings, policy, runnable=RunnableLambda(invoke))


def _assert_approved(pool, state):
    assert state.status == "COMPLETED", state.error_code
    assert state.decision.decision == "APPROVED", state.decision.reason_codes
    with pool.connection() as conn:
        report = VendorRepository(conn).get_run_report(state.run_id)
        account = conn.execute(
            "SELECT account_last4, account_fingerprint FROM vendors WHERE id = %s", (state.vendor_id,),
        ).fetchone()
    assert report["run"]["status"] == "COMPLETED"
    assert report["run"]["decision"] == "APPROVED"
    assert [event["stage"] for event in report["events"]] == [
        "initialize", "validate", "extract", "verify", "screen", "decide", "approved",
    ]
    assert len(report["documents"]) == 3
    assert len(report["extractions"]) >= 7
    assert len(report["checks"]) >= 16
    assert all(check["status"] == "PASS" for check in report["checks"])
    assert report["vendor_id"]["id"] == state.vendor_id
    assert account["account_last4"] == "3456" and len(account["account_fingerprint"]) == 64
    assert len(report["notifications"]) == 1
    assert report["notifications"][0]["status"] == "DELIVERED"
    assert report["notifications"][0]["delivered_at"] is not None
    assert "000123456" not in repr(report)
    assert "ABCDE1234F" not in repr(report)


@pytest.mark.parametrize("scenario", ["approved", "unreadable", "missing", "blocked", "write_failure"])
def test_workflow_routes_and_persists(database, scenario, monkeypatch):
    pool, settings = database
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    policy, seen = load_policy(), []
    provider = OpenRouterSettings(model="test/model", _env_file=None)
    graph = build_graph(pool, settings, policy, provider, extractor=_mock_extractor(provider, policy, seen))
    submission, context = _submission(
        unreadable=scenario == "unreadable", no_documents=scenario in {"missing", "blocked"},
    )
    if scenario == "blocked":
        with pool.connection() as conn:
            conn.execute(
                """INSERT INTO blocklist_entries (id, match_type, match_value_normalized, reason_code, reason)
                   VALUES (%s,'PAN',%s,'TEST','Synthetic fixture')""",
                (uuid4(), submission.input.pan),
            )
    if scenario == "write_failure":
        def fail(*args, **kwargs):
            raise psycopg.OperationalError("Synthetic notification write failure")
        monkeypatch.setattr(VendorRepository, "add_notification", fail)

    state = run_submission(graph, submission, context)
    if scenario == "approved":
        _assert_approved(pool, state)
        assert len(seen) == 3
        return
    with pool.connection() as conn:
        report = VendorRepository(conn).get_run_report(state.run_id)
    assert report["vendor_id"] is None
    if scenario == "write_failure":
        assert state.status == "FAILED" and state.decision is None
        assert report["run"]["decision"] is None and not report["notifications"]
        assert report["events"][-1]["event_type"] == "STAGE_FAILED"
        return
    expected = "REJECTED" if scenario == "blocked" else "PENDING"
    assert state.status == "COMPLETED"
    assert state.decision.decision == expected
    assert report["run"]["decision"] == expected
    assert report["notifications"][0]["status"] == "DELIVERED"
    assert report["events"][-1]["stage"] == expected.lower()
    if scenario == "unreadable":
        assert seen == ["GST_CERTIFICATE", "BANK_PROOF"]
        assert len(report["extractions"]) == 5
        assert "PDF_NO_TEXT" in repr(report["events"])
    else:
        assert "extract" not in [event["stage"] for event in report["events"]]
        assert not seen


@pytest.mark.skipif(os.getenv("RUN_LIVE_OPENROUTER") != "1", reason="Opt-in live OpenRouter test")
def test_live_workflow_happy_path(database):
    pool, settings = database
    provider = OpenRouterSettings()
    assert provider.configured, "Set OPENROUTER_API_KEY and OPENROUTER_MODEL"
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    graph = build_graph(pool, settings, load_policy(), provider)
    submission, context = _submission()
    _assert_approved(pool, run_submission(graph, submission, context))
