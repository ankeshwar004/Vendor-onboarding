import json
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from src.database.repository import VendorRepository
from src.models.schemas import DocumentType, UploadedDocument, VendorSubmissionInput
from src.models.state import WorkflowSubmission
from src.workflow.nodes import UploadContext

_FIXTURES_ROOT = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
_SCENARIOS_PATH = _FIXTURES_ROOT / "scenarios.json"
_DOCUMENTS_DIR = _FIXTURES_ROOT / "documents"


class DemoBlocklistSeed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match_type: str
    match_value_normalized: str
    reason_code: str
    reason: str


class DemoConvenienceCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_name: str
    value: str
    label: str
    rationale: str


class DemoConvenienceDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_type: DocumentType
    filename: str
    label: str
    rationale: str


class DemoScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    number: int
    name: str
    business_problem: str
    expected_initial_outcome: str
    expected_resolved_outcome: str
    features: list[str]
    input_data: dict[str, str]
    document_files: dict[DocumentType, str]
    blocklist_seed: DemoBlocklistSeed | None = None
    convenience_correction: DemoConvenienceCorrection | None = None
    convenience_replacement_document: DemoConvenienceDocument | None = None


def list_demo_scenarios(path: Path = _SCENARIOS_PATH) -> list[DemoScenario]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [DemoScenario.model_validate(item) for item in raw]


def get_demo_scenario(key: str | None, path: Path = _SCENARIOS_PATH) -> DemoScenario | None:
    if not key:
        return None
    return next((item for item in list_demo_scenarios(path) if item.key == key), None)


def inspect_scenario_documents(
    scenario: DemoScenario, documents_dir: Path = _DOCUMENTS_DIR,
) -> list[dict]:
    details = []
    for slot, filename in scenario.document_files.items():
        file_path = documents_dir / filename
        data = file_path.read_bytes()
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            page_count = pdf.page_count
            preview = "\n".join(page.get_text("text").strip() for page in pdf if page.get_text("text").strip())
        details.append({
            "slot": slot.value,
            "filename": filename,
            "byte_size": len(data),
            "page_count": page_count,
            "text_preview": preview or "[Image-only PDF: no embedded text layer]",
        })
    return details


def load_scenario_submission(
    scenario: DemoScenario,
    *,
    demo_session_id: UUID | None = None,
    documents_dir: Path = _DOCUMENTS_DIR,
) -> tuple[WorkflowSubmission, UploadContext]:
    session_id = demo_session_id or uuid4()
    form = VendorSubmissionInput(**scenario.input_data)
    documents: list[UploadedDocument] = []
    pdfs: dict[UUID, bytes] = {}
    for slot, filename in scenario.document_files.items():
        data = (documents_dir / filename).read_bytes()
        document_id = uuid4()
        pdfs[document_id] = data
        documents.append(UploadedDocument(
            document_id=document_id,
            expected_type=slot,
            original_filename=filename,
            mime_type="application/pdf",
            byte_size=len(data),
            sha256=sha256(data).hexdigest(),
        ))
    submission = WorkflowSubmission(
        input=form,
        documents=documents,
        is_demo=True,
        scenario_key=scenario.key,
        scenario_name=scenario.name,
        demo_session_id=session_id,
    )
    return submission, UploadContext(pdfs)


def prepare_demo_environment(pool, scenario: DemoScenario, demo_session_id: UUID) -> None:
    if scenario.blocklist_seed is None:
        return
    seed = scenario.blocklist_seed
    with pool.connection() as conn:
        VendorRepository(conn).seed_demo_blocklist(
            uuid4(),
            demo_session_id=demo_session_id,
            scenario_name=scenario.name,
            match_type=seed.match_type,
            match_value_normalized=seed.match_value_normalized,
            reason_code=seed.reason_code,
            reason=seed.reason,
        )


def load_convenience_replacement_bytes(
    scenario: DemoScenario, documents_dir: Path = _DOCUMENTS_DIR,
) -> tuple[UploadedDocument, bytes] | None:
    replacement = scenario.convenience_replacement_document
    if replacement is None:
        return None
    data = (documents_dir / replacement.filename).read_bytes()
    doc_id = uuid4()
    document = UploadedDocument(
        document_id=doc_id,
        expected_type=replacement.document_type,
        original_filename=replacement.filename,
        mime_type="application/pdf",
        byte_size=len(data),
        sha256=sha256(data).hexdigest(),
    )
    return document, data
