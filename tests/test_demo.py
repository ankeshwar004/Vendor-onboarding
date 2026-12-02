import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver

from src.models.schemas import (
    DocumentExtractionFields, DocumentType, EvidenceStatus, FeedbackAction,
    FeedbackActor, FeedbackCommand, ResponsibleActor,
)
from src.services.demo import (
    get_demo_scenario, inspect_scenario_documents, list_demo_scenarios,
    load_convenience_replacement_bytes, load_scenario_submission,
    prepare_demo_environment,
)
from src.services.extraction import DocumentExtractor
from src.services.screening import screen_vendor
from src.services.storage import LocalDocumentStorage
from src.services.validation import validate_submission
from src.settings import OpenRouterSettings, Settings, VisionSettings, load_policy
from src.ui.dashboard import select_run
from src.ui.demo import build_live_stage_rows, render_demo_scenarios
from src.workflow.graph import build_graph, run_submission, submit_feedback


class _FakePool:
    def open(self):
        return None

    def close(self):
        return None

    @contextmanager
    def connection(self):
        yield object()


def _fake_db(monkeypatch):
    state = {
        "applications": {},
        "submissions": {},
        "documents": {},
        "runs": {},
        "events": {},
        "extractions": {},
        "candidates": {},
        "checks": {},
        "decisions": {},
        "decision_history": {},
        "pending_issues": {},
        "feedback": {},
        "vendors": {},
        "blocklist": [],
        "notifications": {},
    }

    class _Repo:
        def __init__(self, conn):
            self.conn = conn

        def create_application(self, application_id, thread_id, **kwargs):
            state["applications"].setdefault(application_id, {
                "id": application_id, "thread_id": thread_id, "current_run_id": None,
                "feedback_cycle": 0, "status": "SUBMITTED", **kwargs,
            })

        def get_application(self, application_id):
            return state["applications"].get(application_id)

        def create_submission(self, submission_id, **kwargs):
            app_id = kwargs.get("application_id") or submission_id
            self.create_application(
                app_id, app_id, is_demo=kwargs.get("is_demo", False),
                scenario_name=kwargs.get("scenario_name"),
                demo_session_id=kwargs.get("demo_session_id"),
            )
            state["submissions"].setdefault(submission_id, {"id": submission_id, **kwargs})

        def add_document(self, submission_id, document, **kwargs):
            app_id = kwargs.get("application_id") or state["submissions"][submission_id]["application_id"]
            state["documents"][document.document_id] = {
                "id": document.document_id, "application_id": app_id,
                "submission_id": submission_id, "version": document.version,
                "active": True, "expected_type": document.expected_type.value,
                "classified_type": None, "extraction_status": None,
                "classification_confidence": None,
            }

        def create_run(self, run_id, submission_id, **kwargs):
            app_id = kwargs.get("application_id") or state["submissions"][submission_id]["application_id"]
            thread_id = kwargs.get("thread_id") or app_id
            now = datetime.now(timezone.utc)
            state["runs"].setdefault(run_id, {
                "id": run_id, "application_id": app_id, "thread_id": thread_id,
                "submission_id": submission_id, "status": "RUNNING", "current_stage": "initialize",
                "started_at": now, "completed_at": None, "error_code": None, **kwargs,
            })
            state["applications"][app_id]["current_run_id"] = run_id

        def get_run(self, run_id):
            run = state["runs"].get(run_id)
            if not run:
                return None
            decision = state["decisions"].get(run_id, {})
            app = state["applications"][run["application_id"]]
            return {
                **run,
                "scenario_key": app.get("scenario_key"),
                "feedback_cycle": app.get("feedback_cycle", 0),
                "decision": decision.get("decision"),
                "decision_summary": decision.get("summary"),
                "reason_codes": decision.get("reason_codes", []),
                "corrective_actions": decision.get("corrective_actions", []),
                "duration_seconds": 0.12,
            }

        def finish_run(self, run_id, status, error_code=None):
            run = state["runs"][run_id]
            if run["status"] == "RUNNING":
                run["status"] = status.value
                run["error_code"] = error_code
                run["completed_at"] = datetime.now(timezone.utc)
            state["applications"][run["application_id"]]["status"] = status.value

        def add_event(self, run_id, sequence_no, event_type, stage, status, *, safe_payload=None):
            events = state["events"].setdefault(run_id, [])
            if any(item["sequence_no"] == sequence_no for item in events):
                return
            events.append({
                "sequence_no": sequence_no, "event_type": event_type, "stage": stage,
                "status": status, "safe_payload": safe_payload or {},
                "created_at": datetime.now(timezone.utc),
            })
            state["runs"][run_id]["current_stage"] = stage

        def save_extraction(self, run_id, result):
            doc = state["documents"][result.document_id]
            doc["classified_type"] = result.classified_type.value
            doc["classification_confidence"] = result.classification_confidence
            doc["extraction_status"] = "UNKNOWN" if result.classified_type == DocumentType.UNKNOWN else "CLASSIFIED"
            for candidate in result.candidates:
                state["candidates"].setdefault(run_id, []).append({
                    "document_id": result.document_id,
                    "field_name": candidate.field_name,
                    "source": candidate.source.value,
                    "evidence_status": result.field_statuses.get(candidate.field_name, EvidenceStatus.UNVERIFIED).value,
                    "confidence": candidate.confidence,
                    "ocr_confidence": candidate.ocr_confidence,
                    "page_number": candidate.page_number,
                    "model_id": candidate.model_id,
                })

        def add_check(self, check_id, run_id, result, *, document_id=None, safe_evidence_excerpt=None):
            checks = state["checks"].setdefault(run_id, {})
            checks[result.check_code] = {
                "check_code": result.check_code, "status": result.status.value,
                "severity": result.severity.value, "message": result.message,
                "submitted_value_masked": result.submitted_value_masked,
                "extracted_value_masked": result.extracted_value_masked,
                "similarity_score": result.similarity_score, "document_id": document_id,
                "page_number": result.evidence.page_number if result.evidence else None,
                "evidence_excerpt": safe_evidence_excerpt,
            }

        def save_decision(self, run_id, result, *, feedback_cycle=0):
            state["decisions"][run_id] = {
                "decision": result.decision.value, "policy_version": result.policy_version,
                "reason_codes": result.reason_codes, "corrective_actions": result.corrective_actions,
                "summary": result.summary,
            }
            history = state["decision_history"].setdefault(run_id, [])
            if not any(item["feedback_cycle"] == feedback_cycle for item in history):
                history.append({
                    "feedback_cycle": feedback_cycle, "decision": result.decision.value,
                    "summary": result.summary, "created_at": datetime.now(timezone.utc),
                })

        def save_pending_issues(self, run_id, application_id, issues):
            rows = state["pending_issues"].setdefault(run_id, [])
            for issue in issues:
                if any(item["id"] == issue.issue_id for item in rows):
                    continue
                rows.append({
                    "id": issue.issue_id, "application_id": application_id, "run_id": run_id,
                    "feedback_cycle": issue.feedback_cycle, "issue_type": issue.issue_type.value,
                    "issue_code": issue.issue_code, "affected_field": issue.affected_field,
                    "related_document_id": issue.related_document_id, "reason": issue.reason,
                    "required_action": issue.required_action,
                    "resolution_status": issue.resolution_status.value,
                    "responsible_actor": issue.responsible_actor.value,
                })

        def set_waiting(self, run_id, application_id, cycle, *, reviewer):
            state["runs"][run_id]["status"] = "WAITING_FEEDBACK"
            state["applications"][application_id]["status"] = "WAITING_REVIEWER" if reviewer else "WAITING_VENDOR"
            state["applications"][application_id]["feedback_cycle"] = cycle

        def get_feedback(self, feedback_id):
            return state["feedback"].get(feedback_id)

        def record_feedback(self, run_id, command, actor):
            if command.feedback_id in state["feedback"]:
                return False
            state["feedback"][command.feedback_id] = {
                "id": command.feedback_id, "application_id": actor.application_id,
                "run_id": run_id, "issue_id": command.issue_id, "action": command.action.value,
                "actor_role": actor.role.value, "status": "ACCEPTED",
                "created_at": datetime.now(timezone.utc),
            }
            return True

        def complete_feedback(self, feedback_id, issue_id):
            if feedback_id in state["feedback"]:
                state["feedback"][feedback_id]["status"] = "PROCESSED"
            for rows in state["pending_issues"].values():
                for row in rows:
                    if row["id"] == issue_id:
                        row["resolution_status"] = "RESOLVED"

        def update_submission(self, submission_id, form, **kwargs):
            sub = state["submissions"][submission_id]
            sub.update({"gstin": form.gstin, "pan": form.pan, **kwargs})

        def register_vendor(self, vendor_id, submission_id, *, is_demo=False, demo_session_id=None):
            sub = state["submissions"][submission_id]
            state["vendors"][submission_id] = {
                "id": vendor_id, "gstin": sub["gstin"], "pan": sub["pan"],
                "account_fingerprint": sub["account_fingerprint"],
                "is_demo": is_demo, "demo_session_id": demo_session_id,
            }
            return vendor_id

        def find_vendors(self, *, gstin=None, pan=None, account_fingerprint=None, is_demo=False, demo_session_id=None):
            return [
                v for v in state["vendors"].values()
                if v["is_demo"] == is_demo
                and (not is_demo or v["demo_session_id"] == demo_session_id)
                and (v["gstin"] == gstin or v["pan"] == pan or (account_fingerprint and v["account_fingerprint"] == account_fingerprint))
            ]

        def list_active_blocklist(self, *, is_demo=False, demo_session_id=None):
            return [
                item for item in state["blocklist"]
                if item["active"] and item["is_demo"] == is_demo
                and (not is_demo or item["demo_session_id"] == demo_session_id)
            ]

        def seed_demo_blocklist(self, entry_id, *, demo_session_id, scenario_name, match_type, match_value_normalized, reason_code, reason):
            state["blocklist"].append({
                "id": entry_id, "match_type": match_type,
                "match_value_normalized": match_value_normalized,
                "reason_code": reason_code, "reason": reason, "active": True,
                "is_demo": True, "demo_session_id": demo_session_id, "scenario_name": scenario_name,
            })

        def add_notification(self, notification_id, run_id, *, channel, recipient_masked, subject, body, status):
            state["notifications"][(run_id, channel)] = {
                "id": notification_id, "channel": channel, "status": status,
                "subject": subject, "body": body, "delivered_at": datetime.now(timezone.utc),
            }
            return notification_id

        def get_run_report(self, run_id):
            run = self.get_run(run_id)
            if not run:
                return None
            return {
                "run": run,
                "events": sorted(state["events"].get(run_id, []), key=lambda x: x["sequence_no"]),
                "documents": [
                    doc for doc in state["documents"].values()
                    if doc["submission_id"] == run["submission_id"]
                ],
                "extractions": [],
                "extraction_candidates": state["candidates"].get(run_id, []),
                "checks": list(state["checks"].get(run_id, {}).values()),
                "notifications": [
                    val for (rid, _), val in state["notifications"].items() if rid == run_id
                ],
                "pending_issues": state["pending_issues"].get(run_id, []),
                "feedback_history": list(state["feedback"].values()),
                "decision_history": state["decision_history"].get(run_id, []),
                "vendor_id": {"id": state["vendors"][run["submission_id"]]["id"]}
                if run["submission_id"] in state["vendors"] else None,
            }

    class _FakeConn:
        def execute(self, query, params=None):
            q = " ".join(query.split())
            if q.startswith("UPDATE workflow_runs SET status='RUNNING'"):
                run_id, = params
                state["runs"][run_id]["status"] = "RUNNING"
                state["runs"][run_id]["completed_at"] = None
            elif q.startswith("UPDATE applications SET status='PROCESSING'"):
                cycle, app_id = params
                state["applications"][app_id]["status"] = "PROCESSING"
                state["applications"][app_id]["feedback_cycle"] = cycle

    @contextmanager
    def _conn_ctx():
        yield _FakeConn()

    pool = _FakePool()
    pool.connection = _conn_ctx
    for target in (
        "src.database.repository.VendorRepository",
        "src.services.demo.VendorRepository",
        "src.services.screening.VendorRepository",
        "src.ui.demo.VendorRepository",
        "src.workflow.graph.VendorRepository",
        "src.workflow.nodes.VendorRepository",
    ):
        monkeypatch.setattr(target, _Repo)
    return pool, state


def _mock_extractor(policy, seen_calls, *, vision_enabled=False):
    def invoke(messages):
        payload = json.loads(messages[-1].content)
        slot = payload["expected_slot"]
        seen_calls.append(slot)
        text = "\n".join(page["text"] for page in payload["pages"])
        if "Horizon Supplies Private Limited" in text:
            if "GST Registration Certificate" in text:
                classified, page, fields = DocumentType.GST_CERTIFICATE, 1, {
                    "legal_name": "Horizon Supplies Private Limited", "gstin": "29KLMNO5678P1Z2",
                }
            elif "PAN Document" in text:
                classified, page, fields = DocumentType.PAN_DOCUMENT, 1, {
                    "legal_name": "Horizon Supplies Private Limited", "pan": "KLMNO5678P",
                }
            else:
                classified, page, fields = DocumentType.BANK_PROOF, 1, {
                    "account_holder_name": "Horizon Supplies Private Limited",
                    "account_number": "000456789", "ifsc": "HDFC0001234",
                }
        elif "Bank Account Ownership Proof" in text:
            classified, page, fields = DocumentType.BANK_PROOF, 1, {
                "account_holder_name": "Example Private Limited",
                "account_number": "000123456", "ifsc": "ABCD0123A56",
            }
        elif "PAN Document" in text:
            classified, page, fields = DocumentType.PAN_DOCUMENT, 1, {
                "legal_name": "Example Private Limited", "pan": "ABCDE1234F",
            }
        else:
            classified, page, fields = DocumentType.GST_CERTIFICATE, 2, {
                "legal_name": "Example Private Limited", "gstin": "27ABCDE1234F1Z5",
            }
        formatted = {
            key: {"value": value, "confidence": 0.99, "evidence": {"page_number": page, "excerpt": value}}
            for key, value in fields.items()
        }
        return {
            "raw": AIMessage(content="", response_metadata={"finish_reason": "stop"}),
            "parsed": DocumentExtractionFields(classified_type=classified, classification_confidence=0.99, **formatted),
            "parsing_error": None,
        }

    def invoke_vision(messages):
        seen_calls.append("VISION")
        return {
            "raw": AIMessage(content="", response_metadata={"finish_reason": "stop"}),
            "parsed": DocumentExtractionFields(
                classified_type=DocumentType.GST_CERTIFICATE,
                classification_confidence=0.85,
                legal_name={"value": "Example Private Limited", "confidence": 0.85,
                            "evidence": {"page_number": 1, "excerpt": "Example Private Limited"}},
                gstin={"value": "27ABCDE1234F1Z5", "confidence": 0.85,
                       "evidence": {"page_number": 1, "excerpt": "27ABCDE1234F1Z5"}},
            ),
            "parsing_error": None,
        }

    vision_settings = VisionSettings(
        enable_vision_llm=vision_enabled,
        vision_llm_model="test/vision" if vision_enabled else "",
        _env_file=None,
    )
    return DocumentExtractor(
        OpenRouterSettings(api_key="synthetic", model="test/model", _env_file=None),
        policy,
        runnable=RunnableLambda(invoke),
        vision_settings=vision_settings,
        vision_runnable=RunnableLambda(invoke_vision) if vision_enabled else None,
    )


def test_scenario_fixtures_are_valid_and_isolated(tmp_path, monkeypatch):
    scenarios = list_demo_scenarios()
    assert [s.number for s in scenarios] == [0, 1, 2, 3, 4]
    policy = load_policy()
    for scenario in scenarios:
        submission, uploads = load_scenario_submission(scenario)
        check, issues = validate_submission(submission.input, submission.documents, policy)
        assert check.status == "PASS", (scenario.key, issues)
        assert submission.is_demo is True
        assert submission.scenario_key == scenario.key
        assert len(uploads.pdfs) == 3

    degraded = inspect_scenario_documents(get_demo_scenario("low_quality_scan"))
    gst_doc = next(item for item in degraded if item["slot"] == "GST_CERTIFICATE")
    assert gst_doc["text_preview"] == "[Image-only PDF: no embedded text layer]"

    pool, state = _fake_db(monkeypatch)
    s4 = get_demo_scenario("blocklisted_vendor")
    demo_session = uuid4()
    prepare_demo_environment(pool, s4, demo_session)
    sub4, _ = load_scenario_submission(s4, demo_session_id=demo_session)
    with pool.connection() as conn:
        manual_checks = screen_vendor(conn, sub4.input, Settings(
            database_url="postgresql://x:y@localhost/z", app_hmac_secret="s", _env_file=None,
        ).app_hmac_secret, policy, is_demo=False)
        demo_checks = screen_vendor(conn, sub4.input, Settings(
            database_url="postgresql://x:y@localhost/z", app_hmac_secret="s", _env_file=None,
        ).app_hmac_secret, policy, is_demo=True, demo_session_id=demo_session)
    assert all(c.status == "PASS" for c in manual_checks)
    assert any(c.check_code == "BLOCKLIST_IDENTIFIER_MATCH" and c.status == "FAIL" for c in demo_checks)
    assert state["blocklist"][0]["demo_session_id"] == demo_session


def test_all_five_scenarios_execute_real_langgraph_and_resolution(tmp_path, monkeypatch):
    pool, state = _fake_db(monkeypatch)
    policy = load_policy()
    settings = Settings(
        database_url="postgresql://demo:secret@localhost/test",
        app_hmac_secret="synthetic-hmac-secret",
        document_storage_local_dir=tmp_path / "docs",
        _env_file=None,
    )
    provider = OpenRouterSettings(api_key="synthetic", model="test/model", _env_file=None)

    # Scenario 0: Happy Path (repeatable twice across distinct demo sessions)
    seen = []
    runtime = build_graph(
        pool, settings, policy, provider,
        extractor=_mock_extractor(policy, seen),
        storage=LocalDocumentStorage(tmp_path / "docs"),
        checkpointer=InMemorySaver(),
    )
    s0 = get_demo_scenario("happy_path")
    for _ in range(2):
        sub, uploads = load_scenario_submission(s0)
        res = run_submission(runtime, sub, uploads)
        assert res.decision.decision == "APPROVED"

    # Scenario 1: Bank Account Mismatch -> selective re-verification -> APPROVED
    seen.clear()
    s1 = get_demo_scenario("bank_account_mismatch")
    sub1, uploads1 = load_scenario_submission(s1)
    pending1 = run_submission(runtime, sub1, uploads1)
    assert pending1.decision.decision == "PENDING"
    issue1 = next(item for item in pending1.pending_issues if item.issue_code == "ACCOUNT_DOC_MATCH")
    assert issue1.affected_field == "bank_account_number"
    calls_before_resume = len(seen)
    resolved1 = submit_feedback(
        runtime,
        sub1.application_id,
        FeedbackCommand(
            feedback_id=uuid4(),
            issue_id=issue1.issue_id,
            expected_cycle=0,
            action=FeedbackAction.CORRECT_INFORMATION,
            field_updates={"bank_account_number": s1.convenience_correction.value},
            rationale=s1.convenience_correction.rationale,
        ),
        FeedbackActor(actor_id="demo-vendor", role=ResponsibleActor.VENDOR, application_id=sub1.application_id),
    )
    assert resolved1.decision.decision == "APPROVED"
    assert len(seen) == calls_before_resume  # Skipped redundant LLM extraction on field-only fix!
    verify_cycle1 = next(
        e for e in state["events"][sub1.run_id] if e["sequence_no"] > 100 and e["stage"] == "verify"
    )
    assert "ACCOUNT_DOC_MATCH" in verify_cycle1["safe_payload"]["checks"]
    assert "PAN_DOC_MATCH" not in verify_cycle1["safe_payload"]["checks"]

    # Scenario 2: Wrong Document Uploaded -> replace GST certificate -> APPROVED
    seen.clear()
    s2 = get_demo_scenario("wrong_document")
    sub2, uploads2 = load_scenario_submission(s2)
    pending2 = run_submission(runtime, sub2, uploads2)
    assert pending2.decision.decision == "PENDING"
    issue2 = next(item for item in pending2.pending_issues if item.issue_code == "DOC_TYPE_MATCH_GST_CERTIFICATE")
    replacement_doc, replacement_bytes = load_convenience_replacement_bytes(s2)
    resolved2 = submit_feedback(
        runtime,
        sub2.application_id,
        FeedbackCommand(
            feedback_id=uuid4(),
            issue_id=issue2.issue_id,
            expected_cycle=0,
            action=FeedbackAction.REPLACE_DOCUMENT,
            document=replacement_doc,
            rationale=s2.convenience_replacement_document.rationale,
        ),
        FeedbackActor(actor_id="demo-vendor", role=ResponsibleActor.VENDOR, application_id=sub2.application_id),
        uploads=type("U", (), {"pdfs": {replacement_doc.document_id: replacement_bytes}})(),
    )
    assert resolved2.decision.decision == "APPROVED"

    # Scenario 3: Low-Quality Scanned Document -> OCR + Vision escalation -> PENDING (vision-only unverified)
    seen.clear()
    monkeypatch.setattr("src.services.document._ocr_page", lambda page, pol: "")
    vision_runtime = build_graph(
        pool, settings, policy, provider,
        extractor=_mock_extractor(policy, seen, vision_enabled=True),
        storage=LocalDocumentStorage(tmp_path / "docs"),
        checkpointer=InMemorySaver(),
    )
    s3 = get_demo_scenario("low_quality_scan")
    sub3, uploads3 = load_scenario_submission(s3)
    res3 = run_submission(vision_runtime, sub3, uploads3)
    assert res3.decision.decision == "PENDING"
    assert "VISION" in seen
    gst_ext = next(item for item in res3.extractions if item.document_id == sub3.documents[0].document_id)
    assert gst_ext.extraction_methods == ["ocr", "vision"]
    assert gst_ext.field_statuses.get("gstin") == EvidenceStatus.UNVERIFIED

    # Scenario 4: Blocklisted Vendor -> isolated demo seed -> REJECTED
    s4 = get_demo_scenario("blocklisted_vendor")
    session4 = uuid4()
    prepare_demo_environment(pool, s4, session4)
    sub4, uploads4 = load_scenario_submission(s4, demo_session_id=session4)
    res4 = run_submission(runtime, sub4, uploads4)
    assert res4.decision.decision == "REJECTED"
    assert "BLOCKLIST_IDENTIFIER_MATCH" in res4.decision.reason_codes
    assert sub4.submission_id not in state["vendors"]


def test_live_stage_rows_and_dashboard_demo_distinction(tmp_path, monkeypatch):
    rows = build_live_stage_rows({
        "validate": {},
        "extract": {"documents": [{"methods": ["ocr", "vision"], "warnings": ["PDF_OCR_LOW_CONFIDENCE"]}]},
        "verify": {},
        "screen": {},
        "decide": {},
        "persist_pending": {},
        "wait_feedback": {},
    })
    by_stage = {row["Stage"]: row["Status"] for row in rows}
    assert by_stage["OCR"] == "Failed"
    assert by_stage["Vision LLM"] == "Completed"
    assert by_stage["Native text extraction"] == "Skipped"
    assert by_stage["Feedback waiting state"] == "Waiting for feedback"

    import streamlit as st

    frames = []
    metrics = []

    class _Col:
        def metric(self, label, value):
            metrics.append((label, value))

    monkeypatch.setattr("src.ui.dashboard.st.header", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.dashboard.st.subheader", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.dashboard.st.columns", lambda count: [_Col() for _ in range(count)])
    monkeypatch.setattr("src.ui.dashboard.st.radio", lambda *args, **kwargs: "Demo scenarios")
    monkeypatch.setattr("src.ui.dashboard.st.dataframe", lambda data, **kwargs: frames.append(data))
    monkeypatch.setattr("src.ui.dashboard.st.selectbox", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.dashboard.st.text_input", lambda *args, **kwargs: "")

    runs = [
        {
            "id": uuid4(), "started_at": datetime.now(timezone.utc), "status": "COMPLETED",
            "decision": "APPROVED", "is_demo": True, "scenario_name": "Scenario 0: Happy Path",
            "legal_name": "Example Private Limited", "duration_seconds": 1.25, "feedback_cycle": 0,
            "decision_summary": "All mandatory checks passed.",
        },
        {
            "id": uuid4(), "started_at": datetime.now(timezone.utc), "status": "COMPLETED",
            "decision": "REJECTED", "is_demo": False, "scenario_name": None,
            "legal_name": "Manual Co", "duration_seconds": 2.5, "feedback_cycle": 0,
            "decision_summary": "An internal blocking policy applies.",
        },
    ]
    select_run(runs, {}, summary={
        "total_applications": 2, "approved": 1, "pending": 0, "rejected": 1, "failed": 0,
    })
    assert ("Failed runs", 0) in metrics
    assert len(frames[0]) == 1
    assert frames[0][0]["Origin"] == "Demo"
    assert frames[0][0]["Duration (s)"] == 1.25
    assert st.session_state is not None


def test_render_demo_scenarios_runs_and_opens_assistant(tmp_path, monkeypatch):
    import streamlit as st

    pool, state = _fake_db(monkeypatch)
    policy = load_policy()
    settings = Settings(
        database_url="postgresql://demo:secret@localhost/test",
        app_hmac_secret="synthetic-hmac-secret",
        document_storage_local_dir=tmp_path / "docs",
        _env_file=None,
    )
    provider = OpenRouterSettings(api_key="synthetic", model="test/model", _env_file=None)
    seen = []
    runtime = build_graph(
        pool, settings, policy, provider,
        extractor=_mock_extractor(policy, seen),
        storage=LocalDocumentStorage(tmp_path / "docs"),
        checkpointer=InMemorySaver(),
    )

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def empty(self):
            return self

        def dataframe(self, *args, **kwargs):
            return None

        def update(self, *args, **kwargs):
            return None

    class _Col:
        def subheader(self, *args, **kwargs):
            return None

        def markdown(self, *args, **kwargs):
            return None

        def metric(self, *args, **kwargs):
            return None

        def button(self, label, **kwargs):
            key = kwargs.get("key", "")
            return key == "btn_run_bank_account_mismatch" or key.startswith("open_assistant_demo_")

    st.session_state.clear()
    reruns = []
    monkeypatch.setattr("src.ui.demo.st.header", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.subheader", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.caption", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.write", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.markdown", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.divider", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.info", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.dataframe", lambda *args, **kwargs: None)
    monkeypatch.setattr("src.ui.demo.st.container", lambda **kwargs: _Ctx())
    monkeypatch.setattr("src.ui.demo.st.status", lambda *args, **kwargs: _Ctx())
    monkeypatch.setattr("src.ui.demo.st.columns", lambda spec: [_Col() for _ in (spec if isinstance(spec, list) else range(spec))])
    monkeypatch.setattr("src.ui.demo.st.tabs", lambda names: [_Ctx() for _ in names])
    monkeypatch.setattr("src.ui.demo.st.button", lambda label, **kwargs: kwargs.get("key", "").startswith("open_assistant_demo_"))
    monkeypatch.setattr("src.ui.demo.st.rerun", lambda: reruns.append(True))

    render_demo_scenarios(runtime, True, policy)

    assert st.session_state["demo_latest_run_id"] in state["runs"]
    assert st.session_state["workspace_view"] == "Vendor assistant"
    assert st.session_state["assistant_application_id"] == state["runs"][st.session_state["demo_latest_run_id"]]["application_id"]
    assert reruns == [True]
