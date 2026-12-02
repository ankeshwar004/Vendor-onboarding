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
from openai import APIConnectionError
from httpx import Request
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.database.repository import VendorRepository
from src.models.schemas import (
    DocumentExtractionFields, DocumentType, FeedbackAction, FeedbackActor,
    FeedbackCommand, ResponsibleActor, UploadedDocument, VendorSubmissionInput,
)
from src.models.state import WorkflowSubmission
from src.services.extraction import DocumentExtractor
from src.settings import OpenRouterSettings, Settings, load_policy
from src.workflow.graph import build_graph, get_workflow_state, run_submission, submit_feedback
from src.workflow.nodes import UploadContext

_FIXTURES = Path(__file__).parent / "fixtures" / "documents"
_FILES = {
    DocumentType.GST_CERTIFICATE: "gst_certificate.pdf",
    DocumentType.PAN_DOCUMENT: "pan_document.pdf",
    DocumentType.BANK_PROOF: "bank_proof.pdf",
}
_NAME = "Example Private Limited"
_OTHER_OWNER = "Unrelated Trading Limited"
_SENSITIVE = ("000123456", "ABCDE1234F", "27ABCDE1234F1Z5", "demo@example.com", "9876543210")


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


def _submission(*, unreadable=False, no_documents=False, abbreviated=True):
    form = VendorSubmissionInput(
        legal_name="Example Pvt. Ltd." if abbreviated else _NAME, contact_name="Demo",
        contact_email="demo@example.com",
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


def _mock_extractor(settings, policy, seen, *, fail_pan=False, omit_pan=False):
    values = {
        "GST_CERTIFICATE": {"legal_name": _NAME, "gstin": "27ABCDE1234F1Z5"},
        "PAN_DOCUMENT": {"legal_name": _NAME, "pan": "ABCDE1234F"},
        "BANK_PROOF": {"account_holder_name": _NAME, "account_number": "000123456", "ifsc": "ABCD0123A56"},
    }

    def invoke(messages):
        payload = json.loads(messages[-1].content)
        slot = payload["expected_slot"]
        seen.append(slot)
        if slot == "PAN_DOCUMENT" and fail_pan:
            raise APIConnectionError(request=Request("POST", "https://openrouter.ai"))
        text = "\n".join(page["text"] for page in payload["pages"])
        if "Bank Account Ownership Proof" in text:
            slot = "BANK_PROOF"
        extracted = values[slot].copy()
        if slot == "BANK_PROOF" and _OTHER_OWNER in text:
            extracted["account_holder_name"] = _OTHER_OWNER
        if slot == "PAN_DOCUMENT" and omit_pan:
            extracted.pop("pan")
        fields = {
            key: {"value": value, "confidence": 1.0,
                  "evidence": {"page_number": 2 if slot == "GST_CERTIFICATE" else 1, "excerpt": value}}
            for key, value in extracted.items()
        }
        return {
            "raw": AIMessage(content="", response_metadata={"finish_reason": "stop"}),
            "parsed": DocumentExtractionFields(classified_type=slot, classification_confidence=1.0, **fields),
            "parsing_error": None,
        }

    return DocumentExtractor(settings, policy, runnable=RunnableLambda(invoke))


def _seed_blocklist(pool, pan):
    with pool.connection() as conn:
        conn.execute(
            """INSERT INTO blocklist_entries (id, match_type, match_value_normalized, reason_code, reason)
               VALUES (%s,'PAN',%s,'TEST','Synthetic verified fixture')""",
            (uuid4(), pan),
        )


def _assert_completed(report, expected, caplog):
    assert report["run"]["status"] == "COMPLETED"
    assert report["run"]["decision"] == expected
    assert report["events"][-1]["stage"] == expected.lower()
    assert report["events"][-1]["status"] == "COMPLETED"
    sequences = [event["sequence_no"] for event in report["events"]]
    assert sequences == sorted(set(sequences))
    assert bool(report["vendor_id"]) == (expected == "APPROVED")
    notice, = report["notifications"]
    assert notice["channel"] == "IN_APP"
    assert notice["status"] == "DELIVERED" and notice["delivered_at"] is not None
    assert expected in notice["subject"]
    assert all(reason in notice["body"] for reason in report["run"]["reason_codes"])
    if expected != "APPROVED":
        assert report["run"]["corrective_actions"]
        assert all(action in notice["body"] for action in report["run"]["corrective_actions"])
    for secret in _SENSITIVE:
        assert secret not in repr(report)
        assert secret not in caplog.text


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
    assert len(report["extraction_candidates"]) >= 7
    assert {item["source"] for item in report["extraction_candidates"]} == {"native_text"}
    assert len(report["checks"]) >= 16
    assert all(check["status"] == "PASS" for check in report["checks"])
    assert report["vendor_id"]["id"] == state.vendor_id
    assert account["account_last4"] == "3456" and len(account["account_fingerprint"]) == 64
    assert len(report["notifications"]) == 1
    assert report["notifications"][0]["status"] == "DELIVERED"
    assert report["notifications"][0]["delivered_at"] is not None
    assert "000123456" not in repr(report)
    assert "ABCDE1234F" not in repr(report)


@pytest.mark.parametrize("scenario", [
    "approved", "unreadable", "missing", "blocked", "write_failure", "llm_failure",
    "duplicate", "incomplete_verification",
])
def test_workflow_routes_and_persists(database, scenario, monkeypatch, caplog):
    pool, settings = database
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    policy, seen = load_policy(), []
    provider = OpenRouterSettings(model="test/model", _env_file=None)
    extractor = _mock_extractor(
        provider, policy, seen, fail_pan=scenario == "llm_failure",
        omit_pan=scenario == "incomplete_verification",
    )
    graph = build_graph(pool, settings, policy, provider, extractor=extractor)
    submission, context = _submission(
        unreadable=scenario == "unreadable", no_documents=scenario in {"missing", "blocked"},
    )
    if scenario == "blocked":
        _seed_blocklist(pool, submission.input.pan)
    if scenario == "duplicate":
        first = run_submission(graph, *_submission())
        assert first.decision.decision == "APPROVED"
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
    assert state.status == ("COMPLETED" if expected == "REJECTED" else "WAITING_FEEDBACK")
    assert state.decision.decision == expected
    if expected == "REJECTED":
        _assert_completed(report, expected, caplog)
    else:
        assert report["run"]["status"] == "WAITING_FEEDBACK"
        assert report["pending_issues"]
        assert report["decision_history"][-1]["decision"] == "PENDING"
        assert report["vendor_id"] is None
    if scenario == "unreadable":
        assert seen == ["GST_CERTIFICATE", "BANK_PROOF"]
        assert len(report["extractions"]) == 5
        assert "PDF_NO_TEXT" in repr(report["events"])
    elif scenario in {"missing", "blocked"}:
        assert "extract" not in [event["stage"] for event in report["events"]]
        assert not seen
        expected_reason = "REQ_PAN_DOCUMENT" if scenario == "missing" else "BLOCKLIST_IDENTIFIER_MATCH"
        assert expected_reason in report["run"]["reason_codes"]
    elif scenario == "llm_failure":
        assert seen == ["GST_CERTIFICATE", "PAN_DOCUMENT", "PAN_DOCUMENT", "BANK_PROOF"]
        assert "OPENROUTER_UNAVAILABLE" in repr(report["events"])
        assert len(report["extractions"]) == 5
        assert "INCOMPLETE_VERIFICATION" in report["run"]["reason_codes"]
    elif scenario == "incomplete_verification":
        assert len(seen) == 3
        assert "INCOMPLETE_VERIFICATION" in report["run"]["reason_codes"]
        assert any(row["check_code"] == "PAN_DOC_MATCH" and row["status"] == "UNKNOWN"
                   for row in report["checks"])
    elif scenario == "duplicate":
        assert "DUPLICATE_GSTIN" in report["run"]["reason_codes"]
        with pool.connection() as conn:
            vendors = conn.execute("SELECT id FROM vendors").fetchall()
        assert vendors == [{"id": first.vendor_id}]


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


@pytest.mark.parametrize(("scenario", "expected", "reason"), [
    ("valid", "APPROVED", "ALL_MANDATORY_CHECKS_PASSED"),
    ("abbreviation", "APPROVED", "ALL_MANDATORY_CHECKS_PASSED"),
    ("wrong_document", "PENDING", "DOC_TYPE_MATCH_PAN_DOCUMENT"),
    ("bank_owner", "PENDING", "BANK_HOLDER_MATCH"),
    ("blocklist", "REJECTED", "BLOCKLIST_IDENTIFIER_MATCH"),
])
def test_streamlit_submission_history_and_inbox(database, monkeypatch, caplog, scenario, expected, reason):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    pool, settings = database
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    policy, seen = load_policy(), []
    provider = OpenRouterSettings(model="test/model", _env_file=None)
    graph = build_graph(pool, settings, policy, provider, extractor=_mock_extractor(provider, policy, seen))
    st.cache_resource.clear()
    monkeypatch.setenv("DATABASE_URL", settings.database_url.get_secret_value())
    monkeypatch.setenv("APP_HMAC_SECRET", settings.app_hmac_secret.get_secret_value())
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("OPENROUTER_MODEL", provider.model)
    monkeypatch.setattr("src.database.connection.create_pool", lambda settings: pool)
    monkeypatch.setattr("src.workflow.graph.build_graph", lambda *args, **kwargs: graph)

    app = AppTest.from_file(str(_FIXTURES.parents[2] / "app.py"), default_timeout=90).run()
    assert not app.exception
    uploaders = app.get("file_uploader")
    assert len(uploaders) == 3
    if not hasattr(uploaders[0], "upload"):
        pytest.skip("Installed Streamlit AppTest has no file upload support")
    form, _ = _submission(abbreviated=scenario == "abbreviation")
    if scenario == "blocklist":
        _seed_blocklist(pool, form.input.pan)
    data = form.input.model_dump()
    data["bank_account_number"] = form.input.bank_account_number.get_secret_value()
    by_label = {
        "Registered legal name": "legal_name", "Contact email": "contact_email", "GSTIN": "gstin",
        "Contact name": "contact_name", "Contact phone": "contact_phone", "PAN": "pan",
        "Account holder name": "bank_account_holder_name", "IFSC": "ifsc",
        "Account number": "bank_account_number",
    }
    for widget in app.text_input:
        widget.set_value(data[by_label[widget.label]])

    files = _FILES.copy()
    if scenario == "wrong_document":
        files[DocumentType.PAN_DOCUMENT] = files[DocumentType.BANK_PROOF]
    if scenario == "bank_owner":
        files[DocumentType.BANK_PROOF] = "bank_proof_other_owner.pdf"
    for uploader in uploaders:
        name = files[DocumentType(uploader.key)]
        uploader.upload(name, (_FIXTURES / name).read_bytes(), "application/pdf")
    app.button[0].click().run()
    assert not app.exception
    feedback = {"APPROVED": app.success, "PENDING": app.warning, "REJECTED": app.error}[expected]
    assert any(message.value.startswith(expected.capitalize()) for message in feedback)
    assert len(seen) == 3
    assert all(secret not in str(table.value) for table in app.dataframe for secret in _SENSITIVE)
    run_id = app.session_state["latest_run_id"]
    assert any("Completed · Read and classify PDFs" in item.value for item in app.markdown)
    with pool.connection() as conn:
        report = VendorRepository(conn).get_run_report(run_id)
    if expected == "PENDING":
        assert report["run"]["status"] == "WAITING_FEEDBACK"
        assert report["pending_issues"]
    else:
        _assert_completed(report, expected, caplog)
    expected_stages = ["initialize", "validate", "extract", "verify", "screen", "decide"]
    expected_stages += ["plan_issues", "persist_pending"] if expected == "PENDING" else [expected.lower()]
    assert [event["stage"] for event in report["events"]] == expected_stages
    assert reason in report["run"]["reason_codes"]
    if scenario in {"wrong_document", "bank_owner"}:
        check = next(row for row in report["checks"] if row["check_code"] == reason)
        assert check["status"] == "FAIL"
        if scenario == "wrong_document":
            assert "PAN_DOCUMENT" in report["notifications"][0]["body"]
        else:
            assert check["page_number"] == 1 and check["evidence_excerpt"]
    if scenario == "blocklist":
        assert "request a review" in report["notifications"][0]["body"]

    # A fresh browser session reads history from PostgreSQL.
    if scenario != "valid":
        st.cache_resource.clear()
        return
    fresh = AppTest.from_file(str(_FIXTURES.parents[2] / "app.py"), default_timeout=90).run()
    fresh.sidebar.radio[0].set_value("Run dashboard").run()
    assert not fresh.exception
    assert fresh.metric[1].value == "1"
    fresh.text_input[0].set_value(str(run_id)).run()
    assert any("Approved" in message.value for message in fresh.success)
    fresh.sidebar.radio[0].set_value("Vendor inbox").run()
    fresh.text_input[0].set_value(str(run_id)).run()
    assert not fresh.exception
    assert any("Vendor onboarding: APPROVED" in item.value for item in fresh.text)
    st.cache_resource.clear()


def test_completed_thread_replay_is_idempotent_and_recoverable(database):
    pool, settings = database
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    policy, seen = load_policy(), []
    provider = OpenRouterSettings(model="test/model", _env_file=None)
    submission, uploads = _submission()
    first_runtime = build_graph(
        pool, settings, policy, provider,
        extractor=_mock_extractor(provider, policy, seen),
    )

    first = run_submission(first_runtime, submission, uploads)
    replayed = run_submission(first_runtime, submission, uploads)
    reconstructed = build_graph(
        pool, settings, policy, provider,
        extractor=_mock_extractor(provider, policy, seen),
    )
    recovered = get_workflow_state(reconstructed, submission.application_id)

    assert replayed.vendor_id == first.vendor_id
    assert replayed.notification_ids == first.notification_ids
    assert recovered.run_id == first.run_id
    assert recovered.status == "COMPLETED"
    with pool.connection() as conn:
        assert conn.execute(
            "SELECT count(*) AS total FROM vendors WHERE source_submission_id = %s",
            (submission.submission_id,),
        ).fetchone()["total"] == 1
        assert conn.execute(
            "SELECT count(*) AS total FROM notifications WHERE run_id = %s",
            (submission.run_id,),
        ).fetchone()["total"] == 1


def test_pending_replacement_document_resumes_to_approval(database):
    pool, settings = database
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    policy, seen = load_policy(), []
    provider = OpenRouterSettings(model="test/model", _env_file=None)
    runtime = build_graph(pool, settings, policy, provider,
                          extractor=_mock_extractor(provider, policy, seen))
    submission, uploads = _submission()
    old_bank = next(item for item in submission.documents if item.expected_type == DocumentType.BANK_PROOF)
    bad_data = (_FIXTURES / "bank_proof_other_owner.pdf").read_bytes()
    uploads.pdfs[old_bank.document_id] = bad_data
    old_bank.byte_size = len(bad_data)
    old_bank.sha256 = sha256(bad_data).hexdigest()
    pending = run_submission(runtime, submission, uploads)
    issue = next(item for item in pending.pending_issues if item.issue_code == "BANK_HOLDER_MATCH")

    data = (_FIXTURES / "bank_proof.pdf").read_bytes()
    document = UploadedDocument(
        document_id=uuid4(), expected_type=DocumentType.BANK_PROOF,
        original_filename="replacement-bank-proof.pdf", mime_type="application/pdf",
        byte_size=len(data), sha256=sha256(data).hexdigest(),
    )
    command = FeedbackCommand(
        feedback_id=uuid4(), issue_id=issue.issue_id, expected_cycle=0,
        action=FeedbackAction.REPLACE_DOCUMENT, document=document,
    )
    actor = FeedbackActor(
        actor_id="synthetic-vendor", role=ResponsibleActor.VENDOR,
        application_id=submission.application_id,
    )
    resolved = submit_feedback(runtime, submission.application_id, command, actor,
                               UploadContext({document.document_id: data}))
    assert resolved.status == "COMPLETED"
    assert resolved.decision.decision == "APPROVED"
    with pool.connection() as conn:
        report = VendorRepository(conn).get_run_report(resolved.run_id)
    assert [item["decision"] for item in report["decision_history"]] == ["PENDING", "APPROVED"]
    assert report["feedback_history"][0]["status"] == "PROCESSED"
    assert sum(1 for item in report["notifications"] if item["channel"] == "IN_APP") == 1


def test_correction_can_remain_pending_for_another_cycle(database):
    pool, settings = database
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    policy, seen = load_policy(), []
    provider = OpenRouterSettings(model="test/model", _env_file=None)
    runtime = build_graph(pool, settings, policy, provider,
                          extractor=_mock_extractor(provider, policy, seen, omit_pan=True))
    submission, uploads = _submission()
    pending = run_submission(runtime, submission, uploads)
    issue = next(item for item in pending.pending_issues if item.issue_code == "PAN_DOC_MATCH")
    command = FeedbackCommand(
        feedback_id=uuid4(), issue_id=issue.issue_id, expected_cycle=0,
        action=FeedbackAction.CORRECT_INFORMATION,
        field_updates={"pan": "AAAAA1111A"},
    )
    actor = FeedbackActor(
        actor_id="synthetic-vendor", role=ResponsibleActor.VENDOR,
        application_id=submission.application_id,
    )
    repeated = submit_feedback(runtime, submission.application_id, command, actor)
    assert repeated.status == "WAITING_FEEDBACK"
    assert repeated.feedback_cycle == 1
    assert repeated.pending_issues
    with pool.connection() as conn:
        history = VendorRepository(conn).get_run_report(repeated.run_id)["decision_history"]
    assert [item["decision"] for item in history] == ["PENDING", "PENDING"]


def test_conversational_assistant_feedback_flow(database):
    from src.models.schemas import AssistantActionType
    from src.services.assistant import AssistantService
    from src.workflow.assistant import run_assistant_turn
    from tests.test_assistant import _FakeToolChatModel

    pool, settings = database
    with pool.connection() as conn:
        conn.execute("TRUNCATE submissions, blocklist_entries CASCADE")
    policy, seen = load_policy(), []
    provider = OpenRouterSettings(model="test/model", _env_file=None)
    runtime = build_graph(
        pool, settings, policy, provider, extractor=_mock_extractor(provider, policy, seen),
    )
    submission, uploads = _submission()
    bank_doc = next(item for item in submission.documents if item.expected_type == DocumentType.BANK_PROOF)
    bad_data = (_FIXTURES / "bank_proof_other_owner.pdf").read_bytes()
    uploads.pdfs[bank_doc.document_id] = bad_data
    bank_doc.byte_size = len(bad_data)
    bank_doc.sha256 = sha256(bad_data).hexdigest()

    pending = run_submission(runtime, submission, uploads)
    assert pending.decision.decision == "PENDING"
    issue = next(item for item in pending.pending_issues if item.issue_code == "BANK_HOLDER_MATCH")

    actor = FeedbackActor(
        actor_id="synthetic-vendor", role=ResponsibleActor.VENDOR,
        application_id=submission.application_id,
    )
    model = _FakeToolChatModel(scripted_responses=[
        AIMessage(content="", tool_calls=[
            {"id": "t1", "name": "get_pending_issues", "args": {"application_id": str(submission.application_id)}},
            {"id": "t2", "name": "request_document", "args": {
                "application_id": str(submission.application_id),
                "issue_id": str(issue.issue_id),
                "document_type": "BANK_PROOF",
                "reason": "Upload bank proof matching legal name.",
            }},
        ]),
        AIMessage(content="Your application is pending BANK_HOLDER_MATCH. Upload a matching bank proof PDF below."),
    ])
    turn = run_assistant_turn(
        runtime, actor, "Why is my application pending? My PAN is ABCDE1234F.", chat_model=model,
    )
    assert turn.pending_action is not None
    assert turn.pending_action.action_type == AssistantActionType.OPEN_DOCUMENT_UPLOAD

    replacement_bytes = (_FIXTURES / "bank_proof.pdf").read_bytes()
    replacement_doc = UploadedDocument(
        document_id=uuid4(), expected_type=DocumentType.BANK_PROOF,
        original_filename="replacement-bank-proof.pdf", mime_type="application/pdf",
        byte_size=len(replacement_bytes), sha256=sha256(replacement_bytes).hexdigest(),
    )
    submitted = AssistantService(runtime, actor).submit_feedback(
        submission.application_id, issue.issue_id, FeedbackAction.REPLACE_DOCUMENT, 0,
        confirmed=True, document=replacement_doc,
        uploads=UploadContext({replacement_doc.document_id: replacement_bytes}),
    )
    assert submitted["decision"] == "APPROVED"

    with pool.connection() as conn:
        messages = VendorRepository(conn).list_chat_messages(submission.application_id)
    assert len(messages) == 2
    assert "ABCDE1234F" not in repr(messages)
    assert "[REDACTED_PAN]" in messages[0]["redacted_content"]
